"""``IntakeWorker``: S3 notifications from the queue → intake runs, deleted or left to retry.

Everything in memory: the store, ``SqsQueue`` over a stand-in SQS client (with a clock the
test moves) and a fake agent.
"""

import asyncio
import json
from typing import Any

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.adapters.queue.sqs import SqsQueue
from fleetuw.agents.intake import IntakeFailedError, artifacts_base
from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET
from fleetuw.contracts.activities import IntakeInput, IntakeResult
from fleetuw.contracts.refs import ObjectRef
from fleetuw.ports.queue import QueueMessage
from fleetuw.worker import IntakeWorker, Outcome
from tests.support.aws import FakeSqsClient, ManualClock
from tests.support.factories import SHA
from tests.support.personas import RIDGELINE

# S3 events carry the real bucket name; the store is addressed by the logical one.
REAL_INBOX = f"nk-fleetuw-{INBOX_BUCKET}"
QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/111122223333/fleetuw-intake"
MANIFEST = {
    "submission_id": RIDGELINE,
    "broker_code": "BRK-KEYSTONE",
    "insured_name": "Ridgeline",
    "received_at": "2026-11-30T00:00:00+00:00",
    "files": [{"name": "acord125.pdf", "kind": "pdf", "sha256": "a" * 64, "size": 1,
               "content_type": "application/pdf"}],
}  # fmt: skip


def s3_event(key: str, bucket: str = REAL_INBOX) -> str:
    record = {"eventName": "ObjectCreated:Put",
              "s3": {"bucket": {"name": bucket}, "object": {"key": key}}}  # fmt: skip
    return json.dumps({"Records": [record]})


class FakeAgent:
    """Records each run; optionally raises or takes a while."""

    def __init__(self, *, error: Exception | None = None, seconds: float = 0) -> None:
        self.runs: list[IntakeInput] = []
        self.error = error
        self.seconds = seconds

    async def run(self, inp: IntakeInput) -> IntakeResult:
        self.runs.append(inp)
        if self.seconds:
            await asyncio.sleep(self.seconds)
        if self.error:
            raise self.error
        key = f"{artifacts_base(inp.submission_id, inp.run_id)}.json"
        ref = ObjectRef(bucket=ARTIFACTS_BUCKET, key=key, sha256=SHA, size=2)
        return IntakeResult(extract_ref=ref, path_per_doc={}, vehicle_count=1, driver_count=1)


class SpyQueue(SqsQueue):
    def __init__(self, clock: ManualClock) -> None:
        self.sqs = FakeSqsClient(QUEUE_URL, clock, visibility_s=900)
        super().__init__(client=self.sqs, queue_url=QUEUE_URL)
        self.extended: list[int] = []
        self.deleted: list[str] = []

    def send(self, body: str) -> None:
        """What S3 does when the notification fires."""
        self.sqs.send(body)

    async def extend(self, message: QueueMessage, seconds: int) -> None:
        self.extended.append(seconds)
        await super().extend(message, seconds)

    async def delete(self, message: QueueMessage) -> None:
        self.deleted.append(message.id)
        await super().delete(message)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock()


@pytest.fixture
def queue(clock: ManualClock) -> SpyQueue:
    return SpyQueue(clock)


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


async def put_manifest(store: InMemoryObjectStore, sid: str = RIDGELINE) -> ObjectRef:
    return await store.put_bytes(
        INBOX_BUCKET, f"{sid}/manifest.json", json.dumps(MANIFEST).encode()
    )


def worker(
    store: InMemoryObjectStore, queue: SpyQueue, agent: FakeAgent, **kw: Any
) -> IntakeWorker:
    return IntakeWorker(store=store, queue=queue, agent=agent, inbox_bucket=REAL_INBOX, **kw)


async def only_message(queue: SpyQueue) -> QueueMessage:
    [msg] = await queue.receive(wait_s=0)
    return msg


async def test_a_manifest_event_runs_intake_and_deletes_the_message(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    ref = await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    agent = FakeAgent()

    outcome = await worker(store, queue, agent).handle(await only_message(queue))

    assert outcome is Outcome.DONE
    [inp] = agent.runs
    assert (inp.submission_id, inp.run_id) == (RIDGELINE, ref.sha256[:12])
    assert len(queue.deleted) == 1


async def test_keys_arrive_url_encoded_and_are_decoded(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json".replace("-", "%2D")))
    agent = FakeAgent()
    assert await worker(store, queue, agent).handle(await only_message(queue)) is Outcome.DONE
    assert agent.runs[0].submission_id == RIDGELINE


async def test_the_s3_test_event_is_deleted_without_a_run(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    queue.send(json.dumps({"Service": "Amazon S3", "Event": "s3:TestEvent", "Bucket": REAL_INBOX}))
    agent = FakeAgent()
    assert await worker(store, queue, agent).handle(await only_message(queue)) is Outcome.SKIPPED
    assert agent.runs == []
    assert len(queue.deleted) == 1


@pytest.mark.parametrize(
    "body",
    [
        s3_event(f"{RIDGELINE}/acord125.pdf"),
        s3_event(f"{RIDGELINE}/manifest.json", bucket="nk-fleetuw-artifacts"),
    ],
    ids=["not-a-manifest", "other-bucket"],
)
async def test_events_without_an_inbox_manifest_are_deleted_without_a_run(
    store: InMemoryObjectStore, queue: SpyQueue, body: str
) -> None:
    await put_manifest(store)
    queue.send(body)
    agent = FakeAgent()
    assert await worker(store, queue, agent).handle(await only_message(queue)) is Outcome.SKIPPED
    assert agent.runs == []
    assert len(queue.deleted) == 1


@pytest.mark.parametrize("body", ["not json", '{"Records": "nope"}'])
async def test_a_body_that_is_not_an_s3_event_is_rejected_and_deleted(
    store: InMemoryObjectStore, queue: SpyQueue, body: str
) -> None:
    # Retrying cannot fix it, and leaving it would only send it to the dead-letter queue later.
    queue.send(body)
    assert await worker(store, queue, FakeAgent()).handle(await only_message(queue)) is (
        Outcome.REJECTED
    )
    assert len(queue.deleted) == 1


async def test_a_missing_manifest_is_rejected_and_deleted(
    store: InMemoryObjectStore, queue: SpyQueue, caplog: pytest.LogCaptureFixture
) -> None:
    queue.send(s3_event("SUB-2026-0009/manifest.json"))
    agent = FakeAgent()
    assert await worker(store, queue, agent).handle(await only_message(queue)) is (Outcome.REJECTED)
    assert agent.runs == []
    assert len(queue.deleted) == 1
    assert "SUB-2026-0009/manifest.json" in caplog.text


async def test_an_invalid_manifest_is_rejected_and_deleted(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    await store.put_bytes(INBOX_BUCKET, "SUB-1/manifest.json", b'{"submission_id": "SUB-1"}')
    queue.send(s3_event("SUB-1/manifest.json"))
    assert await worker(store, queue, FakeAgent()).handle(await only_message(queue)) is (
        Outcome.REJECTED
    )
    assert len(queue.deleted) == 1


async def test_a_run_whose_report_exists_is_a_duplicate(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    # SQS delivers at least once: a second delivery must not pay for a second Bedrock run.
    ref = await put_manifest(store)
    base = artifacts_base(RIDGELINE, ref.sha256[:12])
    await store.put_bytes(ARTIFACTS_BUCKET, f"{base}.report.json", b"{}")
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    agent = FakeAgent()

    assert await worker(store, queue, agent).handle(await only_message(queue)) is (
        Outcome.DUPLICATE
    )
    assert agent.runs == []
    assert len(queue.deleted) == 1


async def test_intake_failed_is_deleted_because_a_person_must_look(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    agent = FakeAgent(error=IntakeFailedError("no usable extract"))
    assert await worker(store, queue, agent).handle(await only_message(queue)) is Outcome.FAILED
    assert len(queue.deleted) == 1


async def test_any_other_error_leaves_the_message_to_be_retried(
    store: InMemoryObjectStore, queue: SpyQueue, clock: ManualClock
) -> None:
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    agent = FakeAgent(error=RuntimeError("AccessDenied"))

    assert await worker(store, queue, agent).handle(await only_message(queue)) is Outcome.RETRY

    assert queue.deleted == []
    clock.advance(901)
    assert (await only_message(queue)).receive_count == 2  # after 3, SQS dead-letters it


async def test_a_slow_run_keeps_its_message_hidden(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    agent = FakeAgent(seconds=0.2)
    w = worker(store, queue, agent, heartbeat_s=0.05, extend_s=900)

    assert await w.handle(await only_message(queue)) is Outcome.DONE

    assert len(queue.extended) >= 2
    assert set(queue.extended) == {900}


async def test_drain_handles_every_message_then_stops(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    queue.send(json.dumps({"Event": "s3:TestEvent"}))
    agent = FakeAgent()

    handled = await worker(store, queue, agent).run(drain=True)

    assert handled == 2
    assert len(agent.runs) == 1
    assert await queue.receive(wait_s=0) == []


async def test_stop_lets_the_current_message_finish(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    # ECS sends SIGTERM on stop; the CLI turns it into this event.
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    stop = asyncio.Event()
    agent = FakeAgent(seconds=0.1)
    w = worker(store, queue, agent)

    task = asyncio.create_task(w.run(drain=False, stop=stop))
    await asyncio.sleep(0.02)  # the run has started
    stop.set()
    handled = await asyncio.wait_for(task, timeout=2)

    assert handled == 1
    assert len(queue.deleted) == 1


async def test_an_error_reading_the_manifest_is_retried_and_the_worker_goes_on(
    store: InMemoryObjectStore, queue: SpyQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A throttled or denied HeadObject is not a bad manifest: retry it, and keep the loop alive.
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    queue.send(json.dumps({"Event": "s3:TestEvent"}))

    async def throttled(bucket: str, key: str) -> None:
        raise RuntimeError("SlowDown")

    monkeypatch.setattr(store, "stat", throttled)
    handled = await worker(store, queue, FakeAgent()).run(drain=True)

    assert handled == 2
    assert len(queue.deleted) == 1  # only the test event
    assert len(queue.sqs.messages) == 1  # the manifest event waits to be redelivered


async def test_the_heartbeat_defaults_to_half_the_extension(
    store: InMemoryObjectStore, queue: SpyQueue
) -> None:
    # Beating at half the extension renews the message well before it would reappear.
    await put_manifest(store)
    queue.send(s3_event(f"{RIDGELINE}/manifest.json"))
    w = worker(store, queue, FakeAgent(seconds=0.7), extend_s=1)

    assert await w.handle(await only_message(queue)) is Outcome.DONE

    assert queue.extended == [1]
