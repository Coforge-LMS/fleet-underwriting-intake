"""Health, and the MinIO inbox webhook running intake in the background."""

import asyncio
import json
from typing import cast

import pytest
from fastapi.testclient import TestClient

from fleetuw import __version__
from fleetuw.agents.intake import IntakeAgent, IntakeReport
from fleetuw.api import inbox
from fleetuw.api.deps import Deps
from fleetuw.api.inbox import resume_unfinished, run_intake
from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET
from fleetuw.contracts.activities import IntakeInput
from fleetuw.contracts.manifest import MANIFEST_NAME
from fleetuw.contracts.refs import ObjectRef
from fleetuw.domain.extract import SubmissionExtract
from fleetuw.ports.storage import get_model
from fleetuw.seed.build import AcordRenderer, inbox_package
from fleetuw.seed.generate import World
from tests.support.api import Api
from tests.support.personas import AS_OF, RIDGELINE


def _minio_event(*keys: str, bucket: str = INBOX_BUCKET) -> dict[str, object]:
    return {
        "EventName": "s3:ObjectCreated:Put",
        "Records": [{"s3": {"bucket": {"name": bucket}, "object": {"key": key}}} for key in keys],
    }


def _client(token: str | None = None) -> TestClient:
    return Api(minio_webhook_token=token).client


def _with_package(world: World, renderer: AcordRenderer, sid: str = RIDGELINE) -> Api:
    """The API with a fillable broker package in the inbox (AcroForm path: no LLM calls)."""
    api = Api()
    for name, (data, ctype) in inbox_package(world.by_id(sid), renderer, AS_OF).items():
        api.run(api.store.put_bytes(INBOX_BUCKET, f"{sid}/{name}", data, content_type=ctype))
    return api


def test_healthz() -> None:
    with _client() as client:  # runs startup (the resume check) and shutdown too
        r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "service": "api", "version": __version__}


@pytest.mark.slow
def test_a_manifest_put_runs_intake_and_writes_the_artifacts(
    world: World, fake_renderer: AcordRenderer
) -> None:
    api = _with_package(world, fake_renderer)
    manifest = api.run(api.store.stat(INBOX_BUCKET, f"{RIDGELINE}/{MANIFEST_NAME}"))
    assert manifest is not None
    run_id = manifest.sha256[:12]

    r = api.client.post("/events/minio", json=_minio_event(f"{RIDGELINE}%2Fmanifest.json"))

    assert r.status_code == 202
    assert r.json()["started"] == [f"{RIDGELINE}/{run_id}"]
    base = f"extraction/{RIDGELINE}/{run_id}"
    extract_ref = api.run(api.store.stat(ARTIFACTS_BUCKET, f"{base}.json"))
    report_ref = api.run(api.store.stat(ARTIFACTS_BUCKET, f"{base}.report.json"))
    assert extract_ref is not None
    assert report_ref is not None
    extract = api.run(get_model(api.store, extract_ref, SubmissionExtract))
    assert extract.flatten() == world.by_id(RIDGELINE).extract.flatten()
    assert api.run(get_model(api.store, report_ref, IntakeReport)).dq_flags == []


def test_an_intake_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    api = Api()
    manifest = {
        "submission_id": RIDGELINE,
        "broker_code": "BRK-KEYSTONE",
        "insured_name": "Ridgeline",
        "received_at": "2026-11-30T00:00:00+00:00",
        "files": [{"name": "acord125.pdf", "kind": "pdf", "sha256": "a" * 64, "size": 1,
                   "content_type": "application/pdf"}],
    }  # fmt: skip
    api.run(api.store.put_bytes(INBOX_BUCKET, f"{RIDGELINE}/manifest.json",
                                json.dumps(manifest).encode()))  # fmt: skip

    r = api.client.post("/events/minio", json=_minio_event(f"{RIDGELINE}/manifest.json"))

    assert r.status_code == 202  # acknowledged: the PDF is missing, so intake fails
    assert len(r.json()["started"]) == 1
    assert f"intake {RIDGELINE}/" in caplog.text
    assert "failed" in caplog.text


def test_minio_event_ignores_other_keys_and_buckets() -> None:
    r = _client().post(
        "/events/minio",
        json={
            "Records": [
                *_minio_event("x/acord125.pdf")["Records"],  # type: ignore[misc]
                *_minio_event("x/manifest.json", bucket="artifacts")["Records"],
            ]
        },
    )
    assert r.status_code == 202
    assert r.json() == {"accepted": [], "ignored": 2, "started": [], "rejected": []}


@pytest.mark.parametrize("body", [b"not json", b'{"submission_id": "SUB-1"}'])
def test_an_unusable_manifest_is_acknowledged_and_rejected(body: bytes) -> None:
    api = Api()
    api.run(api.store.put_bytes(INBOX_BUCKET, "SUB-1/manifest.json", body))
    r = api.client.post("/events/minio", json=_minio_event("SUB-1%2Fmanifest.json"))
    assert r.status_code == 202
    assert r.json()["rejected"] == ["SUB-1/manifest.json"]
    assert r.json()["started"] == []


def test_a_missing_manifest_is_acknowledged_and_rejected() -> None:
    r = _client().post("/events/minio", json=_minio_event("SUB-9/manifest.json"))
    assert r.status_code == 202
    assert r.json()["rejected"] == ["SUB-9/manifest.json"]


@pytest.mark.parametrize("header", ["s3cret", "Bearer s3cret"])
def test_minio_event_with_valid_token(header: str) -> None:
    r = _client("s3cret").post(
        "/events/minio", json=_minio_event("x/acord125.pdf"), headers={"Authorization": header}
    )
    assert r.status_code == 202


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_minio_event_rejects_missing_or_bad_token(headers: dict[str, str]) -> None:
    r = _client("s3cret").post("/events/minio", json=_minio_event("a/manifest.json"),
                               headers=headers)  # fmt: skip
    assert r.status_code == 401


def test_minio_event_rejects_malformed_body() -> None:
    r = _client().post("/events/minio", json={"Records": [{"nope": 1}]})
    assert r.status_code == 422


@pytest.mark.slow
def test_startup_resumes_a_run_that_has_no_report(
    world: World, fake_renderer: AcordRenderer
) -> None:
    api = _with_package(world, fake_renderer)
    manifest = api.run(api.store.stat(INBOX_BUCKET, f"{RIDGELINE}/{MANIFEST_NAME}"))
    assert manifest is not None
    report = f"extraction/{RIDGELINE}/{manifest.sha256[:12]}.report.json"

    async def resume_twice() -> tuple[int, int]:
        deps = Deps(api.settings, adapters=api.adapters)
        first = await resume_unfinished(deps)
        await asyncio.gather(*first)
        return len(first), len(await resume_unfinished(deps))

    assert api.run(resume_twice()) == (1, 0)  # once the report exists, nothing to resume
    assert api.run(api.store.stat(ARTIFACTS_BUCKET, report)) is not None


def test_a_run_already_in_progress_is_not_started_twice() -> None:
    class _MustNotRun:
        async def run(self, inp: IntakeInput) -> None:
            raise AssertionError("started a second time")

    ref = ObjectRef(bucket=INBOX_BUCKET, key=f"{RIDGELINE}/manifest.json", sha256="a" * 64)
    inp = IntakeInput(submission_id=RIDGELINE, run_id="r1", stage="intake", manifest_ref=ref)
    inbox._running.add(f"{RIDGELINE}/r1")
    try:
        asyncio.run(run_intake(cast(IntakeAgent, _MustNotRun()), inp))
    finally:
        inbox._running.discard(f"{RIDGELINE}/r1")
