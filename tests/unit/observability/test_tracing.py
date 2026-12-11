from typing import Any

import pytest
from opentelemetry.trace import StatusCode
from pydantic import BaseModel

from fleetuw.observability.testing import TestTelemetry, install
from fleetuw.observability.tracing import TracedLLM
from fleetuw.ports.llm import LlmRequest
from tests.support.fake_llm import ScriptedLLM

SECRET_PROMPT = "Driver D01 licence X1234567 born 1980-02-03"


class Answer(BaseModel):
    ok: bool


def _request(key: str = "SUB-7:memo:_") -> LlmRequest:
    return LlmRequest(
        model="unit-sonnet",
        system="be brief",
        messages=[{"role": "user", "content": SECRET_PROMPT}],
        max_tokens=64,
        tier="extract_vision",
        idempotency_key=key,
    )


@pytest.fixture
def otel() -> TestTelemetry:
    return install()


async def test_an_llm_call_is_a_genai_span_with_tokens_and_cost(otel: TestTelemetry) -> None:
    llm = TracedLLM(ScriptedLLM(lambda _r, _o: Answer(ok=True), usd="0.25"))
    with otel.record():
        await llm.parse(_request(), Answer)
    (s,) = [s for s in otel.spans() if s.name == "chat unit-sonnet"]
    a = s.attributes or {}
    assert a["gen_ai.operation.name"] == "chat"
    assert a["gen_ai.provider.name"] == "scripted"
    assert a["gen_ai.request.model"] == "unit-sonnet"
    assert (a["gen_ai.usage.input_tokens"], a["gen_ai.usage.output_tokens"]) == (100, 10)
    assert a["gen_ai.response.finish_reasons"] == ("end_turn",)
    assert a["fleetuw.cost_usd"] == 0.25
    assert a["fleetuw.idempotency_key"] == "SUB-7:memo:_"
    assert a["fleetuw.llm.tier"] == "extract_vision"
    # metadata only: nothing from the prompt or the system text
    assert not any("X1234567" in str(v) or "be brief" in str(v) for v in a.values())


async def test_a_parse_records_refusals(otel: TestTelemetry) -> None:
    llm = TracedLLM(ScriptedLLM(lambda _r, _o: None))
    with otel.record():
        out = await llm.parse(_request("SUB-7:intake:a.pdf"), Answer)
    assert out.value is None
    (s,) = [s for s in otel.spans() if s.name.startswith("chat ")]
    assert (s.attributes or {})["fleetuw.llm.refused"] is True
    assert (s.attributes or {})["fleetuw.llm.output"] == "Answer"


async def test_an_llm_failure_marks_the_span_and_propagates(otel: TestTelemetry) -> None:
    class Down:
        provider = "down"

        async def parse(self, request: LlmRequest, output: Any) -> Any:
            raise ConnectionError("529")

    llm = TracedLLM(Down())
    with otel.record(), pytest.raises(ConnectionError):
        await llm.parse(_request(), Answer)
    (s,) = [s for s in otel.spans() if s.name.startswith("chat ")]
    assert s.status.status_code is StatusCode.ERROR
    assert (s.attributes or {})["gen_ai.provider.name"] == "down"
