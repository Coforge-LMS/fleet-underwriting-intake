"""Spans around the calls worth keeping in the trace files: intake documents and LLM calls.

They carry metadata only: model, tokens, cost and mode. Never a prompt, completion or
extracted value, so no PII reaches the telemetry bucket.

``TracedLLM`` is the outermost LLM decorator so the span sees the price ``MeteredLLM`` put on
the result. Attribute names follow the OTel GenAI semantic conventions where one exists.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

from opentelemetry import trace
from opentelemetry.trace import Span
from pydantic import BaseModel

from fleetuw.ports.llm import LlmParsed, LLMProvider, LlmRequest, LlmText

TRACER: Final = "fleetuw"


def tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER)


@contextmanager
def span(name: str, **attributes: str | int | float | bool) -> Iterator[Span]:
    """A current span; an escaping exception is recorded on it (status ERROR) and re-raised."""
    with tracer().start_as_current_span(name, attributes=attributes) as s:
        yield s


class TracedLLM:
    def __init__(self, inner: LLMProvider) -> None:
        self.inner = inner

    @property
    def provider(self) -> str:
        return str(getattr(self.inner, "provider", "unknown"))

    async def complete(self, request: LlmRequest) -> LlmText:
        with self._span(request) as s:
            result = await self.inner.complete(request)
            self._finish(s, result)
            return result

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        with self._span(request, output=output.__name__) as s:
            result = await self.inner.parse(request, output)
            self._finish(s, result)
            s.set_attribute("fleetuw.llm.refused", result.value is None)
            return result

    @contextmanager
    def _span(self, request: LlmRequest, **extra: str) -> Iterator[Span]:
        provider = self.provider
        attrs: dict[str, str | int | bool] = {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": provider,
            "gen_ai.request.model": request.model,
            "gen_ai.request.max_tokens": request.max_tokens,
            "fleetuw.llm.redact_pii": request.redact_pii,
            "fleetuw.idempotency_key": request.idempotency_key,
        }
        if request.effort:
            attrs["fleetuw.llm.effort"] = request.effort
        attrs.update({f"fleetuw.llm.{k}": v for k, v in extra.items()})
        with span(f"chat {request.model}", **attrs) as s:
            yield s

    @staticmethod
    def _finish(s: Span, result: LlmText | LlmParsed[Any]) -> None:
        u = result.usage
        s.set_attributes(
            {
                "gen_ai.response.model": result.model,
                "gen_ai.usage.input_tokens": u.input_tokens,
                "gen_ai.usage.output_tokens": u.output_tokens,
                "gen_ai.usage.cache_read.input_tokens": u.cache_read_input_tokens,
                "gen_ai.usage.cache_creation.input_tokens": u.cache_creation_input_tokens,
            }
        )
        if result.stop_reason:
            s.set_attribute("gen_ai.response.finish_reasons", [result.stop_reason])
        if result.cost is not None:
            s.set_attribute("fleetuw.cost_usd", float(result.cost.usd))
