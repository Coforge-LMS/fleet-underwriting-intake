"""The LiteLLM adapter: request translation, response mapping and error mapping."""

import asyncio
from typing import Any

import httpx
import pytest
from litellm import exceptions as llm_errors
from pydantic import BaseModel, Field

from fleetuw.adapters.llm import litellm_llm
from fleetuw.adapters.llm.litellm_llm import (
    LiteLLM,
    openai_messages,
    strict_schema,
    strip_reasoning,
)
from fleetuw.llm.models import ModelsConfig
from fleetuw.ports.llm import LlmRequest, LlmRequestError, LlmUnavailableError
from tests.support.factories import make_settings
from tests.support.llm import QWEN, QWEN_OLLAMA, Answer, fake_completion, ok, raises

MODELS = ModelsConfig.model_validate(
    {
        "tiers": {
            "extract_vision": {
                "model": QWEN,
                "deployment": QWEN_OLLAMA,
                "max_tokens": 64,
                "context_window": 32768,
            }
        }
    }
)
PNG_B64 = "iVBORw0KGgo="
HI = '{"city": "C", "population": 1}'


def _req(content: Any = "question", **over: Any) -> LlmRequest:
    fields: dict[str, Any] = {
        "model": QWEN,
        "system": "You extract facts.",
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 64,
        "idempotency_key": "SUB-2026-0001:intake:a.extract",
    }
    return LlmRequest(**(fields | over))


def _llm(handler: Any, seen: list[dict[str, Any]] | None = None, **settings: Any) -> LiteLLM:
    return LiteLLM(
        make_settings(**settings), models=MODELS, acompletion=fake_completion(handler, seen=seen)
    )


# ── message translation ─────────────────────────────────────────────────────────────────
def test_the_system_prompt_becomes_a_plain_system_message() -> None:
    msgs = openai_messages(_req())
    assert msgs[0] == {"role": "system", "content": "You extract facts."}
    assert msgs[1] == {"role": "user", "content": "question"}


def test_no_system_message_without_a_system_prompt() -> None:
    assert openai_messages(_req(system=None)) == [{"role": "user", "content": "question"}]


def test_image_blocks_become_data_urls() -> None:
    source = {"type": "base64", "media_type": "image/png", "data": PNG_B64}
    content = [{"type": "image", "source": source}, {"type": "text", "text": "Which form?"}]
    user = openai_messages(_req(content))[1]["content"]
    assert user == [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG_B64}"}},
        {"type": "text", "text": "Which form?"},
    ]


def test_cache_control_is_dropped_from_text_blocks() -> None:
    block = {"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}
    user = openai_messages(_req([block]))[1]["content"]
    assert user == [{"type": "text", "text": "hi"}]


def test_a_pdf_document_block_is_a_request_error() -> None:
    source = {"type": "base64", "media_type": "application/pdf", "data": "x"}
    with pytest.raises(LlmRequestError, match="document"):
        openai_messages(_req([{"type": "document", "source": source}]))


# ── structured-output schema ────────────────────────────────────────────────────────────
class _Row(BaseModel):
    vin: str


class _Nested(BaseModel):
    name: str
    rows: list[_Row]


class _Holder(BaseModel):
    row: _Row = Field(description="the one row, as printed")


def test_strict_schema_keeps_keys_next_to_a_ref() -> None:
    row = strict_schema(_Holder)["properties"]["row"]
    assert row["description"] == "the one row, as printed"
    assert row["properties"] == {"vin": {"title": "Vin", "type": "string"}}


def test_strict_schema_inlines_refs_and_closes_objects() -> None:
    schema = strict_schema(_Nested)
    assert "$defs" not in schema
    assert "$ref" not in str(schema)
    assert schema["additionalProperties"] is False
    row = schema["properties"]["rows"]["items"]
    assert row["additionalProperties"] is False
    assert row["required"] == ["vin"]
    assert schema["required"] == ["name", "rows"]


# ── reasoning ───────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ('{"a": 1}', '{"a": 1}'),
        ('<think>let me see</think>\n{"a": 1}', '{"a": 1}'),
        ('let me see</think>{"a": 1}', '{"a": 1}'),  # opening tag in the chat template
        ("  plain  ", "plain"),
    ],
)
def test_strip_reasoning(raw: str, clean: str) -> None:
    assert strip_reasoning(raw) == clean


# ── the request sent ────────────────────────────────────────────────────────────────────
async def test_the_tier_deployment_is_the_litellm_model() -> None:
    seen: list[dict[str, Any]] = []
    await _llm(ok(HI), seen).parse(_req(), Answer)
    assert seen[0]["model"] == QWEN_OLLAMA
    assert seen[0]["max_tokens"] == 64
    assert seen[0]["num_retries"] == 0


async def test_api_base_key_and_timeout_come_from_settings() -> None:
    seen: list[dict[str, Any]] = []
    llm = _llm(
        ok(HI),
        seen,
        llm_api_base="http://host.docker.internal:11434",
        llm_api_key="lk-secret",
        llm_timeout_s=42,
    )
    await llm.parse(_req(), Answer)
    assert seen[0]["api_base"] == "http://host.docker.internal:11434"
    assert seen[0]["api_key"] == "lk-secret"
    assert seen[0]["timeout"] == 42


async def test_unset_base_and_key_are_not_sent() -> None:
    seen: list[dict[str, Any]] = []
    await _llm(ok(HI), seen).parse(_req(), Answer)
    assert "api_base" not in seen[0]
    assert "api_key" not in seen[0]


async def test_parse_sends_a_json_schema_response_format() -> None:
    seen: list[dict[str, Any]] = []
    await _llm(ok('{"city": "C", "population": 1}'), seen).parse(_req(), Answer)
    fmt = seen[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "Answer"
    assert fmt["json_schema"]["schema"] == strict_schema(Answer)


async def test_an_unknown_model_is_sent_as_is() -> None:
    seen: list[dict[str, Any]] = []
    await _llm(ok(HI), seen).parse(_req(model="ollama_chat/other:1b"), Answer)
    assert seen[0]["model"] == "ollama_chat/other:1b"
    assert "num_ctx" not in seen[0]


async def test_the_request_tier_picks_deployment_and_context() -> None:
    # Tiers may share a model id; the request names its tier, so each gets its own settings.
    def tier(deployment: str, window: int) -> dict[str, Any]:
        return {"model": QWEN, "deployment": deployment, "max_tokens": 8, "context_window": window}

    models = ModelsConfig.model_validate(
        {
            "tiers": {
                "classify": tier("ollama_chat/small:1b", 8192),
                "extract_vision": tier(QWEN_OLLAMA, 32768),
            }
        }
    )
    seen: list[dict[str, Any]] = []
    llm = LiteLLM(make_settings(), models=models, acompletion=fake_completion(ok(HI), seen=seen))
    await llm.parse(_req(tier="extract_vision"), Answer)
    await llm.parse(_req(tier="classify"), Answer)
    assert (seen[0]["model"], seen[0]["num_ctx"]) == (QWEN_OLLAMA, 32768)
    assert (seen[1]["model"], seen[1]["num_ctx"]) == ("ollama_chat/small:1b", 8192)


async def test_an_unknown_tier_is_a_request_error() -> None:
    with pytest.raises(LlmRequestError, match="tier"):
        await _llm(ok(HI)).parse(_req(tier="nope"), Answer)


async def test_ollama_gets_the_tier_context_window() -> None:
    # Ollama loads a model with a 4096-token context unless told otherwise; one page image
    # alone is about 4000 tokens at 300 dpi, so the extraction prompt would be silently cut.
    seen: list[dict[str, Any]] = []
    await _llm(ok(HI), seen).parse(_req(), Answer)
    assert seen[0]["num_ctx"] == 32768


async def test_other_providers_get_no_num_ctx() -> None:
    tier = {
        "model": QWEN,
        "deployment": "bedrock/qwen.x",
        "max_tokens": 8,
        "context_window": 32768,
    }
    models = ModelsConfig.model_validate({"tiers": {"t": tier}})
    seen: list[dict[str, Any]] = []
    llm = LiteLLM(make_settings(), models=models, acompletion=fake_completion(ok(HI), seen=seen))
    await llm.parse(_req(), Answer)
    assert seen[0]["model"] == "bedrock/qwen.x"
    assert "num_ctx" not in seen[0]


async def test_bedrock_gets_the_aws_region_and_ollama_does_not() -> None:
    tier = {"model": QWEN, "deployment": "bedrock/qwen.x", "max_tokens": 8}
    models = ModelsConfig.model_validate({"tiers": {"t": tier}})
    seen: list[dict[str, Any]] = []
    settings = make_settings(aws_region="us-west-2")
    llm = LiteLLM(settings, models=models, acompletion=fake_completion(ok(HI), seen=seen))
    await llm.parse(_req(), Answer)
    await _llm(ok(HI), seen).parse(_req(), Answer)
    assert seen[0]["aws_region_name"] == "us-west-2"
    assert "aws_region_name" not in seen[1]
    assert llm.provider == "bedrock"


async def test_the_tier_temperature_is_sent() -> None:
    tier = {"model": QWEN, "deployment": QWEN_OLLAMA, "max_tokens": 8, "temperature": 0}
    models = ModelsConfig.model_validate({"tiers": {"t": tier}})
    seen: list[dict[str, Any]] = []
    llm = LiteLLM(make_settings(), models=models, acompletion=fake_completion(ok(HI), seen=seen))

    await llm.parse(_req(), Answer)

    assert seen[0]["temperature"] == 0


async def test_no_temperature_unless_the_tier_sets_it() -> None:
    seen: list[dict[str, Any]] = []
    await _llm(ok(HI), seen).parse(_req(), Answer)
    assert "temperature" not in seen[0]


def _peak_in_flight(max_concurrency: int | None) -> int:
    """How many of three concurrent calls were inside ``acompletion`` at once."""
    in_flight = peak = 0

    async def acompletion(**_kwargs: Any) -> Any:
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0)
        in_flight -= 1
        return ok(HI)({})

    tier = {"model": QWEN, "deployment": QWEN_OLLAMA, "max_tokens": 8}
    models = ModelsConfig.model_validate({"tiers": {"t": tier}, "max_concurrency": max_concurrency})
    llm = LiteLLM(make_settings(), models=models, acompletion=acompletion)

    async def three() -> None:
        await asyncio.gather(*(llm.parse(_req(), Answer) for _ in range(3)))

    asyncio.run(three())
    return peak


def test_max_concurrency_queues_calls_before_they_start() -> None:
    # Ollama answers one request at a time: a queued call must not spend its timeout waiting.
    assert _peak_in_flight(1) == 1


def test_calls_overlap_without_a_concurrency_limit() -> None:
    assert _peak_in_flight(None) == 3


# ── the response ────────────────────────────────────────────────────────────────────────
async def test_parse_validates_the_answer_after_stripping_reasoning() -> None:
    llm = _llm(ok('<think>hmm</think>{"city": "Columbus", "population": 905748}'))
    result = await llm.parse(_req(), Answer)
    assert result.value == Answer(city="Columbus", population=905748)
    assert result.model == QWEN
    assert result.stop_reason == "end_turn"


async def test_parse_reads_the_content_not_the_reasoning() -> None:
    result = await _llm(ok(HI, reasoning="The user wants a city")).parse(_req(), Answer)
    assert result.value == Answer(city="C", population=1)


async def test_running_out_of_tokens_while_reasoning_is_no_answer() -> None:
    # Seen live: max_tokens spent on reasoning leaves content empty, finish_reason "length".
    llm = _llm(ok("", reasoning="Okay, the user asked", finish_reason="length"))
    result = await llm.parse(_req(), Answer)
    assert result.value is None
    assert result.stop_reason == "max_tokens"


async def test_invalid_json_is_none_with_usage_kept() -> None:
    result = await _llm(ok("not json")).parse(_req(), Answer)
    assert result.value is None
    assert result.usage.input_tokens == 100


async def test_a_rejected_answer_is_logged_without_its_values(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Answers hold DOBs and licence numbers, and fleetuw logs reach the telemetry bucket.
    result = await _llm(ok('{"city": "K1234567"}')).parse(_req(), Answer)
    assert result.value is None
    assert "population" in caplog.text
    assert "K1234567" not in caplog.text


@pytest.mark.parametrize(
    ("finish", "stop"),
    [("stop", "end_turn"), ("length", "max_tokens"), ("content_filter", "refusal")],
)
async def test_finish_reasons_map_to_the_port_vocabulary(finish: str, stop: str) -> None:
    result = await _llm(ok('{"city": "C", "population": 1}', finish_reason=finish)).parse(
        _req(), Answer
    )
    assert result.stop_reason == stop
    assert (result.value is None) is (stop != "end_turn")


async def test_cached_prompt_tokens_are_split_out_and_writes_are_not_subtracted() -> None:
    usage = {
        "prompt_tokens": 10_000,
        "completion_tokens": 50,
        "total_tokens": 10_050,
        "prompt_tokens_details": {"cached_tokens": 3_000},
        "cache_creation_input_tokens": 4_000,
    }
    result = await _llm(ok(HI, usage=usage)).parse(_req(), Answer)
    assert result.usage.input_tokens == 7_000
    assert result.usage.cache_read_input_tokens == 3_000
    assert result.usage.cache_creation_input_tokens == 4_000


async def test_usage_counts_prompt_and_completion_tokens() -> None:
    usage = {"prompt_tokens": 1500, "completion_tokens": 300, "total_tokens": 1800}
    result = await _llm(ok(HI, usage=usage)).parse(_req(), Answer)
    assert result.usage.input_tokens == 1500
    assert result.usage.output_tokens == 300
    assert result.usage.cache_read_input_tokens == 0
    assert result.usage.cache_creation_input_tokens == 0


async def test_latency_is_recorded() -> None:
    result = await _llm(ok(HI)).parse(_req(), Answer)
    assert result.latency_ms is not None


def test_provider_is_the_deployment_prefix() -> None:
    assert _llm(ok(HI)).provider == "ollama"


# ── errors ──────────────────────────────────────────────────────────────────────────────
def _resp(status: int) -> httpx.Response:
    return httpx.Response(status, request=httpx.Request("POST", "http://localhost:11434"))


TRANSIENT = [
    llm_errors.APIConnectionError("refused", llm_provider="ollama", model=QWEN_OLLAMA),
    llm_errors.Timeout("slow", model=QWEN_OLLAMA, llm_provider="ollama"),
    llm_errors.RateLimitError("busy", llm_provider="ollama", model=QWEN_OLLAMA),
    llm_errors.ServiceUnavailableError("down", llm_provider="ollama", model=QWEN_OLLAMA),
    llm_errors.InternalServerError("boom", llm_provider="ollama", model=QWEN_OLLAMA),
]
PERMANENT = [
    llm_errors.BadRequestError("bad", model=QWEN_OLLAMA, llm_provider="ollama"),
    llm_errors.AuthenticationError("who", llm_provider="ollama", model=QWEN_OLLAMA),
    llm_errors.NotFoundError("model not pulled", model=QWEN_OLLAMA, llm_provider="ollama"),
    llm_errors.PermissionDeniedError(
        "no", llm_provider="ollama", model=QWEN_OLLAMA, response=_resp(403)
    ),
]


@pytest.mark.parametrize("error", TRANSIENT, ids=lambda e: type(e).__name__)
async def test_transient_errors_are_retryable(error: Exception) -> None:
    with pytest.raises(LlmUnavailableError):
        await _llm(raises(error)).parse(_req(), Answer)


@pytest.mark.parametrize("error", [*PERMANENT, ValueError("unknown provider: olama_chat")],
                         ids=lambda e: type(e).__name__)  # fmt: skip
async def test_permanent_errors_are_not_retried(error: Exception) -> None:
    with pytest.raises(LlmRequestError):
        await _llm(raises(error)).parse(_req(), Answer)


# ── retries ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(litellm_llm, "RETRY_DELAYS_S", (0, 0), raising=False)


def _fails_first(error: Exception, times: int = 1) -> Any:
    calls = {"n": 0}

    def handler(kwargs: dict[str, Any]) -> Any:
        calls["n"] += 1
        if calls["n"] <= times:
            raise error
        return ok(HI)(kwargs)

    return handler


async def test_a_rate_limit_is_retried_then_answered() -> None:
    seen: list[dict[str, Any]] = []
    busy = llm_errors.RateLimitError("busy", llm_provider="bedrock", model=QWEN_OLLAMA)
    result = await _llm(_fails_first(busy), seen).parse(_req(), Answer)
    assert (result.value, len(seen)) == (Answer(city="C", population=1), 2)


async def test_a_transient_error_gives_up_after_three_tries() -> None:
    seen: list[dict[str, Any]] = []
    down = llm_errors.ServiceUnavailableError("down", llm_provider="ollama", model=QWEN_OLLAMA)
    with pytest.raises(LlmUnavailableError):
        await _llm(raises(down), seen).parse(_req(), Answer)
    assert len(seen) == 3


async def test_a_timeout_is_not_retried() -> None:
    # A call that ran out its whole timeout would most likely do it again.
    seen: list[dict[str, Any]] = []
    slow = llm_errors.Timeout("slow", model=QWEN_OLLAMA, llm_provider="ollama")
    with pytest.raises(LlmUnavailableError):
        await _llm(raises(slow), seen).parse(_req(), Answer)
    assert len(seen) == 1


async def test_a_permanent_error_is_tried_once() -> None:
    seen: list[dict[str, Any]] = []
    bad = llm_errors.BadRequestError("bad", model=QWEN_OLLAMA, llm_provider="ollama")
    with pytest.raises(LlmRequestError):
        await _llm(raises(bad), seen).parse(_req(), Answer)
    assert len(seen) == 1
