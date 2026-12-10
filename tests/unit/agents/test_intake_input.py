"""``agents.intake.intake_input``: an inbox manifest → the run's inputs (webhook and worker)."""

import json

import pytest
from pydantic import ValidationError

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.agents.intake import RUN_ID_LEN, STAGE, intake_input
from fleetuw.config.infra import INBOX_BUCKET
from fleetuw.ports.storage import ObjectNotFoundError
from tests.support.personas import RIDGELINE

MANIFEST = {
    "submission_id": RIDGELINE,
    "broker_code": "BRK-KEYSTONE",
    "insured_name": "Ridgeline",
    "received_at": "2026-11-30T00:00:00+00:00",
    "files": [{"name": "acord125.pdf", "kind": "pdf", "sha256": "a" * 64, "size": 1,
               "content_type": "application/pdf"}],
}  # fmt: skip


async def test_the_run_id_is_the_manifest_sha256_prefix() -> None:
    store = InMemoryObjectStore()
    key = f"{RIDGELINE}/manifest.json"
    ref = await store.put_bytes(INBOX_BUCKET, key, json.dumps(MANIFEST).encode())

    inp = await intake_input(store, key)

    assert (inp.submission_id, inp.stage) == (RIDGELINE, STAGE)
    assert inp.run_id == ref.sha256[:RUN_ID_LEN]
    assert inp.manifest_ref == ref


async def test_the_same_manifest_gives_the_same_run_id() -> None:
    # SQS delivers at least once and the webhook can repeat: both must land on the same keys.
    store = InMemoryObjectStore()
    key = f"{RIDGELINE}/manifest.json"
    await store.put_bytes(INBOX_BUCKET, key, json.dumps(MANIFEST).encode())
    assert (await intake_input(store, key)).run_id == (await intake_input(store, key)).run_id


async def test_a_missing_manifest_is_not_found() -> None:
    with pytest.raises(ObjectNotFoundError):
        await intake_input(InMemoryObjectStore(), "SUB-2026-0009/manifest.json")


async def test_an_invalid_manifest_is_a_validation_error() -> None:
    store = InMemoryObjectStore()
    await store.put_bytes(INBOX_BUCKET, "SUB-1/manifest.json", b'{"submission_id": "SUB-1"}')
    with pytest.raises(ValidationError):
        await intake_input(store, "SUB-1/manifest.json")
