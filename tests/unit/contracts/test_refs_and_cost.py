"""Object refs, idempotency keys and cost entries."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from fleetuw.contracts.cost import CostEntry, CostKind, CostSummary, Usage
from fleetuw.contracts.idempotency import idempotency_key, parse_idempotency_key
from fleetuw.contracts.refs import ObjectRef

SHA = "0" * 64


def test_object_ref() -> None:
    ref = ObjectRef(bucket="artifacts", key="extraction/SUB-1/run-1.json", sha256=SHA, size=10)
    assert ref.uri == "s3://artifacts/extraction/SUB-1/run-1.json"
    assert ref == ObjectRef.model_validate_json(ref.model_dump_json())
    with pytest.raises(ValidationError):
        ObjectRef(bucket="Bad_Bucket", key="k", sha256=SHA)
    with pytest.raises(ValidationError):
        ObjectRef(bucket="artifacts", key="/leading-slash", sha256=SHA)
    with pytest.raises(ValidationError):
        ObjectRef(bucket="artifacts", key="k", sha256="xyz")


def test_object_ref_is_hashable_and_immutable() -> None:
    ref = ObjectRef(bucket="artifacts", key="k", sha256=SHA)
    assert {ref, ref} == {ref}


def test_idempotency_key_round_trip() -> None:
    key = idempotency_key("SUB-0001", "driver_mvr", "D07")
    assert key == "SUB-0001:driver_mvr:D07"
    assert parse_idempotency_key(key) == ("SUB-0001", "driver_mvr", "D07")
    assert idempotency_key("SUB-0001", "decision") == "SUB-0001:decision:_"


def test_idempotency_key_rejects_separator_in_parts() -> None:
    with pytest.raises(ValueError, match=":"):
        idempotency_key("SUB:1", "x")


def test_cost_summary_adds_entries() -> None:
    llm = CostEntry(
        kind=CostKind.LLM,
        provider="anthropic",
        product="claude-sonnet-5-5",
        usage=Usage(input_tokens=1000, output_tokens=200, cache_read_input_tokens=500),
        usd=Decimal("0.012345"),
        idempotency_key="SUB-1:intake:acord129",
    )
    mvr = CostEntry(
        kind=CostKind.VENDOR,
        provider="sambasafety",
        product="mvr",
        units=1,
        usd=Decimal("9.50"),
        idempotency_key="SUB-1:driver_mvr:D01",
    )
    s = CostSummary.of([llm, mvr])
    assert s.total_usd == Decimal("9.512345")
    assert s.llm_usd == Decimal("0.012345")
    assert s.vendor_usd == Decimal("9.50")
    assert s.input_tokens == 1000
    assert s.output_tokens == 200
    assert s.entries == 2
    assert CostSummary.of([]) == CostSummary()


def test_cost_must_be_non_negative() -> None:
    with pytest.raises(ValidationError):
        CostEntry(
            kind=CostKind.VENDOR,
            provider="x",
            product="y",
            usd=Decimal(-1),
            idempotency_key="a:b:c",
        )
