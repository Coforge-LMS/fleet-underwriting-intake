"""PII redaction, cost metering and spend-cap decorators."""

from decimal import Decimal
from typing import Any

import httpx2
import pytest

from fleetuw.adapters.llm.anthropic import ClaudeLLM
from fleetuw.adapters.llm.decorators import (
    REDACTED,
    BudgetExceededError,
    BudgetLLM,
    MeteredLLM,
    PiiRedactingLLM,
    redact_messages,
    redact_text,
)
from fleetuw.contracts.cost import CostKind
from fleetuw.cost.pricing import Pricing
from fleetuw.ports import LLMProvider
from fleetuw.ports.llm import LlmRequest
from tests.support.factories import make_settings
from tests.support.fake_llm import ScriptedLLM
from tests.support.llm import Answer, foundry_client, message, ok
from tests.support.paths import CONFIG

PRICING = Pricing.from_yaml(CONFIG / "pricing.yaml")


def test_labelled_dob_licence_and_ssn_are_masked() -> None:
    text = (
        "Driver D04 DOB: 04/12/1981, LICENSE #: K1234567 (OH). SSN 123-45-6789. "
        "Policy effective 01/01/2027."
    )
    out = redact_text(text)
    assert "04/12/1981" not in out
    assert "K1234567" not in out
    assert "123-45-6789" not in out
    assert "01/01/2027" in out  # unlabelled dates (policy dates) are extraction targets
    assert out.count(REDACTED) == 3


def test_json_keys_are_masked() -> None:
    out = redact_text('{"date_of_birth": "1981-04-12", "license_number": "K12", "name": "Ann"}')
    assert "1981-04-12" not in out
    assert "K12" not in out
    assert '"name": "Ann"' in out


def test_other_text_is_untouched() -> None:
    text = "Ridgeline Freight LLC, USDOT 1695145, 12 tractors, garaged in Columbus OH 43215."
    assert redact_text(text) == text


def test_image_and_document_blocks_pass_through() -> None:
    source = {"type": "base64", "media_type": "application/pdf", "data": "x"}
    doc = {"type": "document", "source": source}
    text_block: dict[str, Any] = {"type": "text", "text": "DOB 1/2/1980"}
    msgs: list[dict[str, Any]] = [{"role": "user", "content": [doc, text_block]}]
    out = redact_messages(msgs)
    assert out[0]["content"][0] is doc
    assert out[0]["content"][1]["text"] == f"DOB {REDACTED}"
    assert text_block["text"] == "DOB 1/2/1980"  # input not mutated


def _llm(seen: list[dict[str, Any]], text: str = '{"city": "C", "population": 1}') -> LLMProvider:
    return ClaudeLLM(make_settings(), client=foundry_client(ok(text), seen=seen))


def _req(redact: bool) -> LlmRequest:
    return LlmRequest(
        model="claude-sonnet-5-5",
        messages=[{"role": "user", "content": "DOB: 04/12/1981"}],
        max_tokens=10,
        redact_pii=redact,
        idempotency_key="SUB-2026-0003:intake:acord127.extract",
    )


async def test_redactor_applies_only_when_requested() -> None:
    seen: list[dict[str, Any]] = []
    llm = PiiRedactingLLM(_llm(seen))
    await llm.complete(_req(True))
    await llm.parse(_req(False), Answer)
    assert seen[0]["body"]["messages"][0]["content"] == f"DOB: {REDACTED}"
    assert seen[1]["body"]["messages"][0]["content"] == "DOB: 04/12/1981"
    assert llm.provider == "foundry"


async def test_metering_attaches_a_priced_cost_entry() -> None:
    llm = MeteredLLM(PiiRedactingLLM(_llm([])), pricing=PRICING)
    result = await llm.parse(_req(False), Answer)
    assert result.cost is not None
    assert result.cost.kind is CostKind.LLM
    assert result.cost.provider == "foundry"
    assert result.cost.product == "claude-sonnet-5-5"
    assert result.cost.idempotency_key == "SUB-2026-0003:intake:acord127.extract"
    # 100 in x $2 + 20 out x $10 + 50 cache write x $2.50 per MTok
    assert result.cost.usd == Decimal("0.000525")
    text = await llm.complete(_req(False))
    assert text.cost is not None


async def test_refusals_are_still_billed() -> None:
    def handler(_b: dict[str, Any], _r: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=message("", stop_reason="refusal"))

    llm = MeteredLLM(ClaudeLLM(make_settings(), client=foundry_client(handler)), pricing=PRICING)
    result = await llm.parse(_req(False), Answer)
    assert result.value is None
    assert result.cost is not None
    assert result.cost.usd > 0


async def test_budget_refuses_the_call_after_the_cap_is_reached() -> None:
    inner = ScriptedLLM(lambda _r, _o: None, usd="0.6")
    llm = BudgetLLM(inner, budget_usd=Decimal(1))
    req = LlmRequest(model="claude-haiku-5-5", messages=[{"role": "user", "content": "hi"}],
                     max_tokens=8, idempotency_key="SUB-1:eval:a")  # fmt: skip
    await llm.complete(req)  # $0.6 spent
    await llm.parse(req, Answer)  # still under: allowed, overshoots to $1.2
    with pytest.raises(BudgetExceededError, match="budget"):
        await llm.complete(req)
    assert len(inner.requests) == 2
    assert llm.spent_usd == Decimal("1.2")
