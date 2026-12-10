"""``LiteLLM``: every LLM call through ``litellm.acompletion`` (ADR-016).

- Routing: a request names a model id (the pricing key); ``config/models/<env>.yaml`` maps it
  to a LiteLLM model string (``deployment``), e.g. ``ollama_chat/qwen3-vl:8b-instruct``
  on-prem. Changing provider is a config change.
- Messages: callers build provider-neutral blocks (``text``, base64 ``image``); they are
  translated to the OpenAI chat format here. A PDF ``document`` block is rejected: the
  configured vision models read images only. Prompt-cache hints are dropped.
- Structured output: ``response_format`` with a strict JSON schema, then pydantic validation
  here. A refusal, truncation or schema mismatch returns ``value=None`` with usage intact.
- Thinking models: the reasoning is not part of the answer. LiteLLM returns it separately
  (``reasoning_content``); a ``<think>`` block left in the content is stripped too. Reasoning
  spends ``max_tokens``: running out mid-reasoning is ``stop_reason="max_tokens"``.
- Routing: the request's ``tier`` picks the deployment, ``temperature`` and
  ``context_window``. Ollama loads a model with a 4096-token context unless told (and reloads
  it when the size changes); the window is sent as ``num_ctx``.
- Bedrock (``bedrock/…``, FLEETUW_ENV=aws): the region is ``AWS_REGION``; LiteLLM signs
  with boto3's default credentials (the ECS task role), so no key is configured.
- Concurrency: at most ``max_concurrency`` calls are in flight, process-wide. Ollama answers
  one request at a time; without the gate a queued call would spend its timeout waiting.
- Errors map to ``LlmUnavailableError`` (transient) or ``LlmRequestError`` (do not retry; this
  includes any non-HTTP error LiteLLM raises, such as an unknown provider prefix). A transient
  error other than a timeout is retried here, waiting ``RETRY_DELAYS_S`` between tries, while
  holding the concurrency slot. A timeout is not retried: it would most likely time out again.
  LiteLLM's own retries are off (``num_retries=0``).
"""

import asyncio
import contextlib
import logging
import re
import time
from typing import Any, Final

import litellm
import openai
from pydantic import BaseModel

from fleetuw.adapters.llm._common import parsed_value, usage_from
from fleetuw.config.settings import Settings, get_settings
from fleetuw.llm.models import ModelsConfig, ModelsConfigError, ModelTier
from fleetuw.ports.llm import (
    LlmParsed,
    LlmRequest,
    LlmRequestError,
    LlmText,
    LlmUnavailableError,
)

log = logging.getLogger(__name__)

_RETRYABLE_STATUS: Final = frozenset({408, 409, 429})
# Waits between tries of a transient error: three tries in all.
RETRY_DELAYS_S: tuple[float, ...] = (2, 8)
# OpenAI finish_reason → the port's stop_reason vocabulary.
_STOP: Final = {
    "stop": "end_turn",
    "length": "max_tokens",
    "content_filter": "refusal",
    "tool_calls": "tool_use",
}
_THINK: Final = re.compile(r"<think>.*?</think>", re.DOTALL)


class LiteLLM:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        models: ModelsConfig | None = None,
        acompletion: Any | None = None,
    ) -> None:
        """``acompletion`` replaces ``litellm.acompletion`` (tests)."""
        self._settings = settings or get_settings()
        if models is None and self._settings.models_path.exists():
            models = ModelsConfig.from_yaml(self._settings.models_path)
        self._models = models
        self._acompletion = acompletion or litellm.acompletion
        self._schemas: dict[type[BaseModel], dict[str, Any]] = {}
        limit = models.max_concurrency if models else None
        self._gate = asyncio.Semaphore(limit) if limit else None

    @property
    def provider(self) -> str:
        """The provider the tiers route to (``ollama``), for cost entries and spans."""
        tiers = self._models.tiers.values() if self._models else []
        found = {_provider_of(t.deployment) for t in tiers}
        return found.pop() if len(found) == 1 else "litellm"

    async def complete(self, request: LlmRequest) -> LlmText:
        resp, latency = await self._create(request, response_format=None)
        choice = resp.choices[0]
        return LlmText(
            text=strip_reasoning(choice.message.content or ""),
            model=request.model,
            usage=usage_from(resp.usage),
            stop_reason=_stop_reason(choice.finish_reason),
            latency_ms=latency,
        )

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        resp, latency = await self._create(request, response_format=self._format(output))
        choice = resp.choices[0]
        stop = _stop_reason(choice.finish_reason)
        if stop in {"refusal", "max_tokens"}:
            log.warning("no structured answer (%s): stop_reason=%s", request.idempotency_key, stop)
        return LlmParsed[T](
            value=parsed_value(output, strip_reasoning(choice.message.content or ""), stop),
            model=request.model,
            usage=usage_from(resp.usage),
            stop_reason=stop,
            latency_ms=latency,
        )

    # ── internals ──────────────────────────────────────────────────────────────────────────
    def _format(self, output: type[BaseModel]) -> dict[str, Any]:
        if output not in self._schemas:
            self._schemas[output] = {
                "type": "json_schema",
                "json_schema": {
                    "name": output.__name__,
                    "schema": strict_schema(output),
                    "strict": True,
                },
            }
        return self._schemas[output]

    async def _create(
        self, request: LlmRequest, *, response_format: dict[str, Any] | None
    ) -> tuple[Any, int]:
        s = self._settings
        tier = self._tier(request)
        deployment = tier.deployment if tier else request.model
        kwargs: dict[str, Any] = {
            "model": deployment,
            "messages": openai_messages(request),
            "max_tokens": request.max_tokens,
            "timeout": s.llm_timeout_s,
            "num_retries": 0,
        }
        if s.llm_api_base:
            kwargs["api_base"] = s.llm_api_base
        if s.llm_api_key is not None:
            kwargs["api_key"] = s.llm_api_key.get_secret_value()
        if response_format is not None:
            kwargs["response_format"] = response_format
        if tier and tier.temperature is not None:
            kwargs["temperature"] = tier.temperature
        if tier and tier.context_window and _provider_of(deployment) == "ollama":
            kwargs["num_ctx"] = tier.context_window
        if _provider_of(deployment) == "bedrock":
            # Credentials come from boto3's chain (the ECS task role); only the region is ours.
            kwargs["aws_region_name"] = s.aws_region
        async with self._gate or contextlib.nullcontext():
            start = time.monotonic()  # the timeout and latency start once a slot is free
            for delay in (*RETRY_DELAYS_S, None):
                try:
                    resp = await self._acompletion(**kwargs)
                    break
                except Exception as e:
                    error = _mapped(e)
                    if (
                        delay is None
                        or not isinstance(error, LlmUnavailableError)
                        or isinstance(e, openai.APITimeoutError)
                    ):
                        raise error from e
                    log.warning("%s; retrying in %ss (%s)", error, delay, request.idempotency_key)
                    await asyncio.sleep(delay)
        return resp, int((time.monotonic() - start) * 1000)

    def _tier(self, request: LlmRequest) -> ModelTier | None:
        if self._models is None:
            return None
        if request.tier is None:
            return self._models.tier_for_model(request.model)
        try:
            return self._models.tier(request.tier)
        except ModelsConfigError as e:
            raise LlmRequestError(str(e)) from e


def openai_messages(request: LlmRequest) -> list[dict[str, Any]]:
    """The request's system prompt and messages in the OpenAI chat format LiteLLM takes."""
    out: list[dict[str, Any]] = []
    if request.system:
        out.append({"role": "system", "content": request.system})
    for msg in request.messages:
        content = msg["content"]
        if isinstance(content, list):
            content = [_block(b) for b in content]
        out.append({"role": msg["role"], "content": content})
    return out


def _block(block: dict[str, Any]) -> dict[str, Any]:
    kind = block.get("type")
    if kind == "text":
        return {"type": "text", "text": block["text"]}
    if kind == "image" and block.get("source", {}).get("type") == "base64":
        src = block["source"]
        url = f"data:{src['media_type']};base64,{src['data']}"
        return {"type": "image_url", "image_url": {"url": url}}
    raise LlmRequestError(
        f"unsupported content block {kind!r}: send text or base64 images "
        "(PDF documents must be sent as page images)"
    )


def strict_schema(output: type[BaseModel]) -> dict[str, Any]:
    """``output``'s JSON schema with ``$ref``s inlined and every object closed and fully
    required, the shape constrained decoding (Ollama ``format``, OpenAI strict) accepts."""
    schema = output.model_json_schema()
    defs = schema.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            siblings = {k: walk(v) for k, v in node.items() if k != "$ref"}
            return {**walk(defs[node["$ref"].rsplit("/", 1)[-1]]), **siblings}
        out = {k: walk(v) for k, v in node.items()}
        if out.get("type") == "object" and "properties" in out:
            out["additionalProperties"] = False
            out["required"] = list(out["properties"])
        return out

    result: dict[str, Any] = walk(schema)
    return result


def strip_reasoning(text: str) -> str:
    """The answer without a thinking model's ``<think>…</think>`` preamble."""
    text = _THINK.sub("", text)
    if "</think>" in text:  # the opening tag was part of the chat template
        text = text.rsplit("</think>", 1)[1]
    return text.strip()


def _mapped(e: Exception) -> LlmUnavailableError | LlmRequestError:
    if isinstance(e, openai.APIConnectionError):  # includes timeouts
        return LlmUnavailableError(f"LLM connection failed: {e}")
    if isinstance(e, openai.OpenAIError):
        status = getattr(e, "status_code", None)
        if isinstance(status, int) and (status >= 500 or status in _RETRYABLE_STATUS):
            return LlmUnavailableError(f"LLM returned {status}: {e}")
        return LlmRequestError(f"LLM returned {status}: {e}")
    # e.g. ValueError for an unknown provider prefix
    return LlmRequestError(f"LLM call failed: {type(e).__name__}: {e}")


def _stop_reason(finish_reason: str | None) -> str | None:
    return _STOP.get(finish_reason, finish_reason) if finish_reason else None


def _provider_of(deployment: str) -> str:
    prefix = deployment.split("/", 1)[0] if "/" in deployment else "litellm"
    return prefix.removesuffix("_chat")
