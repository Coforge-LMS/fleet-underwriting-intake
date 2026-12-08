"""Cost metering: one ``CostEntry`` per LLM or vendor call, summed into ``CostSummary``."""

from collections.abc import Iterable
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Usd = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]
IdempotencyKey = Annotated[str, StringConstraints(pattern=r"^[^:]+:[^:]+:[^:]+$")]


class CostKind(StrEnum):
    LLM = "llm"
    VENDOR = "vendor"


class Usage(BaseModel):
    """Token usage as reported by the Anthropic Messages API."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)


class CostEntry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: CostKind
    provider: str = Field(min_length=1)
    product: str = Field(min_length=1, description="Model id or vendor product (mvr, csa…)")
    usage: Usage | None = None
    units: int = Field(default=1, ge=0)
    usd: Usd
    idempotency_key: IdempotencyKey


class CostSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    total_usd: Decimal = Decimal(0)
    llm_usd: Decimal = Decimal(0)
    vendor_usd: Decimal = Decimal(0)
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    entries: int = 0

    @classmethod
    def of(cls, entries: Iterable[CostEntry]) -> Self:
        total = llm = vendor = Decimal(0)
        tokens_in = tokens_out = cache_read = cache_write = n = 0
        for e in entries:
            n += 1
            total += e.usd
            if e.kind is CostKind.LLM:
                llm += e.usd
            else:
                vendor += e.usd
            if e.usage:
                tokens_in += e.usage.input_tokens
                tokens_out += e.usage.output_tokens
                cache_read += e.usage.cache_read_input_tokens
                cache_write += e.usage.cache_creation_input_tokens
        return cls(
            total_usd=total,
            llm_usd=llm,
            vendor_usd=vendor,
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            cache_read_input_tokens=cache_read,
            cache_creation_input_tokens=cache_write,
            entries=n,
        )

    def __add__(self, other: "CostSummary") -> "CostSummary":
        return CostSummary(
            total_usd=self.total_usd + other.total_usd,
            llm_usd=self.llm_usd + other.llm_usd,
            vendor_usd=self.vendor_usd + other.vendor_usd,
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_input_tokens=self.cache_read_input_tokens + other.cache_read_input_tokens,
            cache_creation_input_tokens=(
                self.cache_creation_input_tokens + other.cache_creation_input_tokens
            ),
            entries=self.entries + other.entries,
        )
