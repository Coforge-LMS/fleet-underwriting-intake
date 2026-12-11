from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from fleetuw import __version__
from fleetuw.cli import app
from tests.support.fakes import cli_object_store
from tests.support.paths import CONFIG, CONTRACTS, ROOT

if TYPE_CHECKING:
    from fleetuw.adapters.memory import InMemoryObjectStore
    from fleetuw.contracts.activities import IntakeInput, IntakeResult

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_commands_are_registered() -> None:
    from typer.main import get_group

    assert {"intake", "inbox", "acord", "extraction"} <= set(get_group(app).commands)
    out = runner.invoke(app, ["--help"]).stdout
    for command in ("fetch-acord", "acord", "inbox", "extraction"):
        assert command in out
    for gone in ("seed", " llm "):
        assert gone not in out


def test_acord_inventory_check_needs_the_blanks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ACORD_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    result = runner.invoke(app, ["acord", "inventory", "--check"])
    assert result.exit_code == 1
    assert "make fetch-acord" in result.output


@pytest.mark.acord
def test_committed_inventories_match_the_blanks(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support.acord import real_blank_cache

    if real_blank_cache() is None:
        pytest.skip("licensed ACORD blanks not in .cache/acord")
    monkeypatch.setenv("ACORD_CACHE_DIR", str(ROOT / ".cache" / "acord"))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    monkeypatch.setenv("CONTRACTS_DIR", str(CONTRACTS))
    result = runner.invoke(app, ["acord", "inventory", "--check"])
    assert result.exit_code == 0, result.output
    assert "up to date" in result.output


def test_fetch_acord_reports_a_sha_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleetuw.documents.inventory import BlankMismatchError
    from fleetuw.seed import runner as seed_runner

    def boom(*_: object, **__: object) -> None:
        raise BlankMismatchError("ACORD 129 (2009/11): sha256 deadbeef")

    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    monkeypatch.setattr(seed_runner, "fetch_acord", boom)
    result = runner.invoke(app, ["fetch-acord"])
    assert result.exit_code == 1
    assert "sha256 deadbeef" in result.output


def test_inbox_drop_without_the_blanks_fails_clearly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cli_object_store(monkeypatch)
    monkeypatch.setenv("ACORD_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    result = runner.invoke(app, ["inbox", "drop", "SUB-2026-0001"])
    assert result.exit_code == 1
    assert "make fetch-acord" in result.output


# ── fleetuw intake (run, worker) ───────────────────────────────────────────────────────────
_MANIFEST = {
    "submission_id": "SUB-2026-0002",
    "broker_code": "BRK-KEYSTONE",
    "insured_name": "Summit",
    "received_at": "2026-11-30T00:00:00+00:00",
    "files": [{"name": "acord125.pdf", "kind": "pdf", "sha256": "a" * 64, "size": 1,
               "content_type": "application/pdf"}],
}  # fmt: skip


class _Agent:
    def __init__(self, error: Exception | None = None) -> None:
        self.runs: list[object] = []
        self.error = error

    async def run(self, inp: "IntakeInput") -> "IntakeResult":
        from fleetuw.contracts.activities import IntakeResult
        from fleetuw.contracts.refs import ObjectRef
        from tests.support.factories import SHA

        self.runs.append(inp)
        if self.error:
            raise self.error
        key = f"extraction/{inp.submission_id}/{inp.run_id}.json"
        ref = ObjectRef(bucket="artifacts", key=key, sha256=SHA, size=2)
        return IntakeResult(extract_ref=ref, path_per_doc={}, vehicle_count=3, driver_count=4)


def _intake_cli(monkeypatch: pytest.MonkeyPatch, agent: _Agent) -> "InMemoryObjectStore":
    """The test profile, an in-memory store the test holds, and a fake agent."""
    import asyncio
    import json

    from fleetuw.config import wiring

    monkeypatch.setenv("ADAPTERS_PROFILE", "test")
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    store = cli_object_store(monkeypatch)
    monkeypatch.setattr(wiring, "intake_agent", lambda _adapters: agent)
    asyncio.run(store.put_bytes("submissions-inbox", "SUB-2026-0002/manifest.json",
                                json.dumps(_MANIFEST).encode()))  # fmt: skip
    return store


def test_intake_run_prints_the_run_and_its_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    agent = _Agent()
    store = _intake_cli(monkeypatch, agent)
    ref = asyncio.run(store.stat("submissions-inbox", "SUB-2026-0002/manifest.json"))
    assert ref is not None
    run_id = ref.sha256[:12]

    result = runner.invoke(app, ["intake", "run", "SUB-2026-0002"])

    assert result.exit_code == 0, result.output
    assert len(agent.runs) == 1
    assert f"extraction/SUB-2026-0002/{run_id}.json" in result.output
    assert f"extraction/SUB-2026-0002/{run_id}.report.json" in result.output


def test_intake_run_exits_2_when_the_manifest_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = _Agent()
    _intake_cli(monkeypatch, agent)
    result = runner.invoke(app, ["intake", "run", "SUB-2026-0009"])
    assert result.exit_code == 2
    assert "SUB-2026-0009/manifest.json" in result.output
    assert agent.runs == []


def test_intake_run_exits_1_when_intake_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleetuw.agents.intake import IntakeFailedError

    _intake_cli(monkeypatch, _Agent(error=IntakeFailedError("no usable extract")))
    result = runner.invoke(app, ["intake", "run", "SUB-2026-0002"])
    assert result.exit_code == 1
    assert "no usable extract" in result.output


def test_intake_run_exits_3_on_an_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1 means "intake failed, read the report"; a crash (no report written) needs its own code.
    _intake_cli(monkeypatch, _Agent(error=RuntimeError("AccessDenied: bedrock:InvokeModel")))
    result = runner.invoke(app, ["intake", "run", "SUB-2026-0002"])
    assert result.exit_code == 3, result.output
    assert "AccessDenied: bedrock:InvokeModel" in result.output


def test_intake_run_explains_a_manifest_it_may_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without s3:ListBucket, S3 answers a HEAD on a missing key with 403, not 404.
    agent = _Agent()
    store = _intake_cli(monkeypatch, agent)

    async def denied(bucket: str, key: str) -> None:
        raise PermissionError(f"AccessDenied: HeadObject {bucket}/{key}")

    monkeypatch.setattr(store, "stat", denied)
    result = runner.invoke(app, ["intake", "run", "SUB-2026-0002"])

    assert result.exit_code == 3, result.output
    assert "SUB-2026-0002/manifest.json" in result.output
    assert "s3:ListBucket" in result.output
    assert agent.runs == []


def test_intake_worker_drain_handles_the_queue_then_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    from fleetuw.adapters.queue.sqs import SqsQueue
    from fleetuw.config import wiring
    from tests.support.aws import FakeSqsClient, ManualClock

    agent = _Agent()
    _intake_cli(monkeypatch, agent)
    url = "https://sqs.us-east-1.amazonaws.com/111122223333/fleetuw-intake"
    sqs = FakeSqsClient(url, ManualClock())
    queue = SqsQueue(client=sqs, queue_url=url)
    record = {"s3": {"bucket": {"name": "submissions-inbox"},
                     "object": {"key": "SUB-2026-0002/manifest.json"}}}  # fmt: skip
    sqs.send(json.dumps({"Records": [record]}))
    monkeypatch.setattr(wiring, "inbox_queue", lambda _settings: queue)

    result = runner.invoke(app, ["intake", "worker", "--drain"])

    assert result.exit_code == 0, result.output
    assert len(agent.runs) == 1
    assert "1 message" in result.output


def test_intake_worker_in_the_test_profile_ignores_the_bucket_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The in-memory store never adds the prefix, so its events carry the logical name.
    import json

    from fleetuw.adapters.queue.sqs import SqsQueue
    from fleetuw.config import wiring
    from tests.support.aws import FakeSqsClient, ManualClock

    agent = _Agent()
    _intake_cli(monkeypatch, agent)
    monkeypatch.setenv("S3_BUCKET_PREFIX", "nk-fleetuw-")
    url = "https://sqs.us-east-1.amazonaws.com/111122223333/fleetuw-intake"
    sqs = FakeSqsClient(url, ManualClock())
    record = {"s3": {"bucket": {"name": "submissions-inbox"},
                     "object": {"key": "SUB-2026-0002/manifest.json"}}}  # fmt: skip
    sqs.send(json.dumps({"Records": [record]}))
    monkeypatch.setattr(wiring, "inbox_queue", lambda _s: SqsQueue(client=sqs, queue_url=url))

    result = runner.invoke(app, ["intake", "worker", "--drain"])

    assert result.exit_code == 0, result.output
    assert len(agent.runs) == 1
