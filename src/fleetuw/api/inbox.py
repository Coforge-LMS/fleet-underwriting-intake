"""The MinIO inbox webhook: one intake run per manifest, in the background.

The run id is the manifest's sha256 prefix, so a repeated notification rewrites the same
``artifacts/extraction/{sid}/{run_id}.*`` objects instead of making new ones. Runs live in
this process: at startup, ``resume_unfinished`` restarts any run a restart cut short.
"""

import asyncio
import hmac
import logging
from typing import Annotated, Final
from urllib.parse import unquote_plus

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from opentelemetry import trace
from pydantic import BaseModel, Field, ValidationError

from fleetuw.agents.intake import IntakeAgent, artifacts_base
from fleetuw.api.deps import Deps
from fleetuw.config import infra
from fleetuw.contracts.activities import IntakeInput
from fleetuw.contracts.manifest import SubmissionManifest
from fleetuw.observability.tracing import span
from fleetuw.ports.storage import ObjectNotFoundError, get_model

log = logging.getLogger("fleetuw.api")

# Part of every LLM idempotency key (``{sid}:intake:{file}.extract``).
STAGE: Final = "intake"
RUN_ID_LEN: Final = 12


class _S3Bucket(BaseModel):
    name: str


class _S3Object(BaseModel):
    key: str


class _S3(BaseModel):
    bucket: _S3Bucket
    object: _S3Object


class _Record(BaseModel):
    s3: _S3


class MinioEvent(BaseModel):
    """The subset of a MinIO/S3 bucket notification we need."""

    EventName: str | None = None
    Records: list[_Record] = Field(default_factory=list)


class MinioEventResult(BaseModel):
    accepted: list[str]
    ignored: int
    started: list[str] = Field(
        default_factory=list, description="``{submission_id}/{run_id}`` of each run started"
    )
    rejected: list[str] = Field(
        default_factory=list, description="Manifests that cannot start a run (logged, not retried)"
    )


async def intake_input(deps: Deps, key: str) -> IntakeInput:
    """The run inputs for an inbox manifest; ObjectNotFoundError / ValidationError if unusable."""
    ref = await deps.store.stat(infra.INBOX_BUCKET, key)
    if ref is None:
        raise ObjectNotFoundError(f"{infra.INBOX_BUCKET}/{key}")
    manifest = await get_model(deps.store, ref, SubmissionManifest)
    return IntakeInput(
        submission_id=manifest.submission_id,
        run_id=ref.sha256[:RUN_ID_LEN],
        stage=STAGE,
        manifest_ref=ref,
    )


# Runs in progress in this process, so a repeated event or a resume never starts a second one.
_running: set[str] = set()


async def run_intake(agent: IntakeAgent, inp: IntakeInput) -> None:
    """Run intake; a failure is logged (so it reaches the telemetry bucket), never raised."""
    run = f"{inp.submission_id}/{inp.run_id}"
    if run in _running:
        log.info("intake %s is already running", run)
        return
    attrs = {"fleetuw.submission_id": inp.submission_id, "fleetuw.run_id": inp.run_id}
    _running.add(run)
    try:
        with span("intake", **attrs):
            try:
                await agent.run(inp)
            except Exception:
                log.exception("intake %s failed", run)
    finally:
        _running.discard(run)


async def resume_unfinished(deps: Deps) -> list[asyncio.Task[None]]:
    """Start intake again for inbox manifests whose run has no report: the process that ran
    it stopped first, and MinIO, which got its 202, will not send the event again.

    shortcut: lists the whole inbox at every start, and a run that dies before its report
    (a file missing or changed since its manifest) is retried at every start; move to a
    run ledger when the inbox holds thousands of packages.
    """
    tasks: list[asyncio.Task[None]] = []
    for key in await deps.store.list_keys(infra.INBOX_BUCKET):
        if not key.endswith(infra.INBOX_TRIGGER_SUFFIX):
            continue
        try:
            inp = await intake_input(deps, key)
        except (ObjectNotFoundError, ValidationError) as exc:
            log.warning("inbox manifest skipped on resume: %s: %s", key, exc)
            continue
        report = f"{artifacts_base(inp.submission_id, inp.run_id)}.report.json"
        if await deps.store.stat(infra.ARTIFACTS_BUCKET, report) is None:
            log.info("resuming intake %s/%s", inp.submission_id, inp.run_id)
            tasks.append(asyncio.create_task(run_intake(deps.intake, inp)))
    return tasks


def inbox_router(deps: Deps) -> APIRouter:
    router = APIRouter()

    def check_webhook_token(
        authorization: Annotated[str | None, Header()] = None,
    ) -> None:
        expected = deps.settings.minio_webhook_token
        if expected is None:
            return
        presented = (authorization or "").removeprefix("Bearer ").strip()
        if not hmac.compare_digest(presented, expected.get_secret_value()):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid webhook token")

    @router.post(
        "/events/minio",
        status_code=status.HTTP_202_ACCEPTED,
        dependencies=[Depends(check_webhook_token)],
    )
    async def minio_event(event: MinioEvent, background: BackgroundTasks) -> MinioEventResult:
        accepted: list[str] = []
        ignored = 0
        for record in event.Records:
            key = unquote_plus(record.s3.object.key)
            if record.s3.bucket.name == infra.INBOX_BUCKET and key.endswith(
                infra.INBOX_TRIGGER_SUFFIX
            ):
                accepted.append(key)
            else:
                ignored += 1
        # MinIO's queue is ordered and retries any non-2xx, so a permanent problem (manifest
        # gone or invalid) must be acknowledged, or it blocks every later notification.
        started: list[str] = []
        rejected: list[str] = []
        for key in accepted:
            log.info("inbox manifest received: %s", key)
            trace.get_current_span().set_attribute("fleetuw.submission_id", key.split("/")[0])
            try:
                inp = await intake_input(deps, key)
            except (ObjectNotFoundError, ValidationError) as exc:
                log.warning("inbox manifest rejected: %s: %s", key, exc)
                rejected.append(key)
                continue
            background.add_task(run_intake, deps.intake, inp)
            started.append(f"{inp.submission_id}/{inp.run_id}")
        return MinioEventResult(
            accepted=accepted, ignored=ignored, started=started, rejected=rejected
        )

    return router
