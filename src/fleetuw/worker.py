"""The intake worker: S3 notifications from the inbox queue → intake runs (FLEETUW_ENV=aws).

The AWS counterpart of the on-prem webhook (``fleetuw.api.inbox``). A ``manifest.json`` PUT
in the inbox bucket makes S3 send an event to the queue; the worker receives it, runs intake
for each manifest key and decides what happens to the message:

==========================================  ==========  ===========================
Message                                     Outcome     Message afterwards
==========================================  ==========  ===========================
``s3:TestEvent``, or no inbox manifest key  SKIPPED     deleted
not an S3 event; manifest missing/invalid   REJECTED    deleted (retrying won't fix it)
the run's report is already in the store    DUPLICATE   deleted (at-least-once delivery)
intake finished                             DONE        deleted
``IntakeFailedError``                       FAILED      deleted (report written; a person looks)
any other error (reading the manifest too)  RETRY       left: redelivered, then dead-lettered
==========================================  ==========  ===========================

While intake runs, a heartbeat extends the message's visibility timeout (by ``extend_s``,
every ``extend_s / 2`` by default) so a long run is not handed to a second worker.
Duplicate runs would be harmless (same run id, same keys) but each costs Bedrock tokens.
"""

import asyncio
import contextlib
import logging
from enum import StrEnum
from typing import Protocol
from urllib.parse import unquote_plus

from pydantic import BaseModel, Field, ValidationError

from fleetuw.agents.intake import IntakeFailedError, artifacts_base, intake_input
from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET, INBOX_TRIGGER_SUFFIX
from fleetuw.contracts.activities import IntakeInput, IntakeResult
from fleetuw.observability.tracing import span
from fleetuw.ports.queue import MessageQueue, QueueMessage
from fleetuw.ports.storage import ObjectNotFoundError, ObjectStore

log = logging.getLogger("fleetuw.worker")


class Outcome(StrEnum):
    SKIPPED = "skipped"
    REJECTED = "rejected"
    DUPLICATE = "duplicate"
    DONE = "done"
    FAILED = "failed"
    RETRY = "retry"


_DELETE = frozenset(Outcome) - {Outcome.RETRY}
# Worst first: the outcome a message with several manifests reports.
_RANK = [Outcome.RETRY, Outcome.FAILED, Outcome.REJECTED, Outcome.DONE, Outcome.DUPLICATE]


class _S3Bucket(BaseModel):
    name: str


class _S3Object(BaseModel):
    key: str  # URL-encoded: a space arrives as "+"


class _S3(BaseModel):
    bucket: _S3Bucket
    object: _S3Object


class _Record(BaseModel):
    s3: _S3


class S3Event(BaseModel):
    """The subset of an S3 bucket notification the worker needs. Extra fields are ignored.

    S3 sends one ``s3:TestEvent`` (no ``Records``) when a notification is saved.
    """

    Event: str | None = None
    Records: list[_Record] = Field(default_factory=list)


def manifest_keys(event: S3Event, bucket: str) -> list[str]:
    """Decoded keys in ``bucket`` (the real, prefixed name) that end in ``manifest.json``."""
    keys = (unquote_plus(r.s3.object.key) for r in event.Records if r.s3.bucket.name == bucket)
    return [k for k in keys if k.endswith(INBOX_TRIGGER_SUFFIX)]


class Agent(Protocol):
    async def run(self, inp: IntakeInput) -> IntakeResult: ...


class IntakeWorker:
    def __init__(
        self,
        *,
        store: ObjectStore,
        queue: MessageQueue,
        agent: Agent,
        inbox_bucket: str = INBOX_BUCKET,
        wait_s: int = 20,
        heartbeat_s: float | None = None,
        extend_s: int = 900,
    ) -> None:
        """``inbox_bucket``: the bucket name S3 events carry (``wiring.inbox_bucket_name``).
        ``heartbeat_s``: default ``extend_s / 2``, renewing well before the message reappears."""
        self._store = store
        self._queue = queue
        self._agent = agent
        self._inbox_bucket = inbox_bucket
        self._wait_s = wait_s
        self._heartbeat_s = extend_s / 2 if heartbeat_s is None else heartbeat_s
        self._extend_s = extend_s

    async def run(self, *, drain: bool = False, stop: asyncio.Event | None = None) -> int:
        """Handle messages until ``stop`` is set, or (``drain``) the queue is empty.

        Returns how many messages were handled. ``stop`` is checked between messages, so the
        one in progress always finishes.
        """
        handled = 0
        while stop is None or not stop.is_set():
            messages = await self._queue.receive(max_messages=1, wait_s=self._wait_s)
            if not messages:
                if drain:
                    break
                continue
            for message in messages:
                await self.handle(message)
                handled += 1
        return handled

    async def handle(self, message: QueueMessage) -> Outcome:
        """Process one message, delete it unless it should be retried, return the outcome."""
        outcome = await self._outcome(message)
        log.info(
            "queue message %s (delivery %d): %s",
            message.id,
            message.receive_count,
            outcome.value,
        )
        if outcome in _DELETE:
            await self._queue.delete(message)
        return outcome

    async def _outcome(self, message: QueueMessage) -> Outcome:
        try:
            event = S3Event.model_validate_json(message.body)
        except ValidationError as e:
            log.warning("queue message %s is not an S3 event: %s", message.id, e)
            return Outcome.REJECTED
        if event.Event == "s3:TestEvent":
            return Outcome.SKIPPED
        keys = manifest_keys(event, self._inbox_bucket)
        if not keys:
            return Outcome.SKIPPED
        outcomes = [await self._manifest(message, key) for key in keys]
        return min(outcomes, key=_RANK.index)

    async def _manifest(self, message: QueueMessage, key: str) -> Outcome:
        try:
            inp = await intake_input(self._store, key)
        except (ObjectNotFoundError, ValidationError) as e:
            log.warning("inbox manifest rejected: %s: %s", key, e)
            return Outcome.REJECTED
        except Exception:  # throttled or denied: not a bad manifest, so retry it
            log.exception("inbox manifest %s could not be read; the message will be retried", key)
            return Outcome.RETRY
        run = f"{inp.submission_id}/{inp.run_id}"
        report = f"{artifacts_base(inp.submission_id, inp.run_id)}.report.json"
        try:
            if await self._store.stat(ARTIFACTS_BUCKET, report) is not None:
                log.info("intake %s already has a report: duplicate delivery", run)
                return Outcome.DUPLICATE
            attrs = {"fleetuw.submission_id": inp.submission_id, "fleetuw.run_id": inp.run_id}
            with span("intake", **attrs):
                result = await self._with_heartbeat(message, inp)
        except IntakeFailedError as e:
            log.warning("intake %s failed: %s", run, e)
            return Outcome.FAILED
        except Exception:
            log.exception("intake %s errored; the message will be retried", run)
            return Outcome.RETRY
        log.info(
            "intake %s done: %s flags=%s vehicles=%d drivers=%d $%s",
            run,
            result.extract_ref.key,
            [f.value for f in result.dq_flags],
            result.vehicle_count,
            result.driver_count,
            result.cost.total_usd,
        )
        return Outcome.DONE

    async def _with_heartbeat(self, message: QueueMessage, inp: IntakeInput) -> IntakeResult:
        async def beat() -> None:
            while True:
                await asyncio.sleep(self._heartbeat_s)
                try:
                    await self._queue.extend(message, self._extend_s)
                except Exception:  # a missed beat risks a duplicate run, not a lost one
                    log.warning("could not extend queue message %s", message.id, exc_info=True)

        heartbeat = asyncio.create_task(beat())
        try:
            return await self._agent.run(inp)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
