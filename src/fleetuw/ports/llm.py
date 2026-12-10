"""LLMProvider: LLM calls behind a port (the live LiteLLM adapter, or a fake in tests).

Message content uses provider-neutral blocks: ``text`` and base64 ``image``. The adapter
translates them for the provider.
"""

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from fleetuw.contracts.cost import CostEntry, Usage


class LlmRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    system: str | None = None
    messages: list[dict[str, Any]] = Field(min_length=1)
    max_tokens: int = Field(ge=1)
    tier: str | None = Field(
        default=None,
        description="The models-file tier that picks the deployment and context window; "
        "without it the first tier running ``model`` does",
    )
    idempotency_key: str = Field(description="Names the call in its trace span and cost entry")
    redact_pii: bool = Field(
        default=True,
        description="Mask licence numbers, DOBs and SSNs in text blocks before the call. "
        "Set False only where those values are the extraction target (ACORD 127/163).",
    )


class LlmText(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    model: str
    usage: Usage
    stop_reason: str | None = None
    cost: CostEntry | None = Field(default=None, description="Set by the metering decorator")
    latency_ms: int | None = Field(default=None, ge=0)


class LlmParsed[T: BaseModel](BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    value: T | None = Field(description="None when the model refused")
    model: str
    usage: Usage
    stop_reason: str | None = None
    cost: CostEntry | None = Field(default=None, description="Set by the metering decorator")
    latency_ms: int | None = Field(default=None, ge=0)


@runtime_checkable
class LLMProvider(Protocol):
    async def complete(self, request: LlmRequest) -> LlmText: ...

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        """Structured output validated against ``output``."""
        ...


class LlmUnavailableError(RuntimeError):
    """Transient: connection error, timeout, 429, 5xx/529. Safe to retry."""


class LlmRequestError(RuntimeError):
    """Permanent: bad request, auth or missing configuration. Do not retry."""
