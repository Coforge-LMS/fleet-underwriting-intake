"""Prices per model, and the cost of one LLM call.

LLM prices are USD per million tokens (MTok). A call's cost is::

    input x in + output x out + cache_read x read + cache_write x write(ttl)

Models with a long-context tier (Claude Haiku 5.5 above 100K prompt tokens) switch their
input and output rates when the *whole* prompt (uncached + cache read + cache write) exceeds
the threshold. Results are rounded half-up to 6 decimal places (micro-dollars), the precision
of ``contracts.cost.Usd``.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetuw.contracts.cost import CostEntry, CostKind, Usage

_MTOK = Decimal(1_000_000)
_MICRO = Decimal("0.000001")

CacheTtl = Literal["5m", "1h"]


class PricingError(LookupError):
    pass


class ModelPrice(BaseModel):
    """USD per million tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)
    cache_read: Decimal = Field(ge=0)
    cache_write_5m: Decimal = Field(ge=0)
    cache_write_1h: Decimal = Field(ge=0)
    long_context_threshold: int | None = Field(default=None, ge=1)
    long_context_input: Decimal | None = Field(default=None, ge=0)
    long_context_output: Decimal | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _tier_complete(self) -> Self:
        tier = (self.long_context_threshold, self.long_context_input, self.long_context_output)
        if any(v is not None for v in tier) and not all(v is not None for v in tier):
            raise ValueError("long-context tier needs threshold, input and output together")
        return self


class Pricing(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    models: dict[str, ModelPrice]

    @classmethod
    def from_yaml(cls, path: Path) -> Self:
        raw = yaml.safe_load(path.read_text())
        return cls.model_validate({"models": raw["models"]})

    def model(self, model: str) -> ModelPrice:
        try:
            return self.models[model]
        except KeyError:
            raise PricingError(f"no price for model {model!r} in pricing.yaml") from None

    def llm_cost(self, model: str, usage: Usage, *, cache_ttl: CacheTtl = "5m") -> Decimal:
        p = self.model(model)
        rate_in, rate_out = p.input, p.output
        prompt = (
            usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
        )
        if (
            p.long_context_threshold is not None
            and p.long_context_input is not None
            and p.long_context_output is not None
            and prompt > p.long_context_threshold
        ):
            rate_in, rate_out = p.long_context_input, p.long_context_output
        write = p.cache_write_1h if cache_ttl == "1h" else p.cache_write_5m
        micro_usd = (
            usage.input_tokens * rate_in
            + usage.output_tokens * rate_out
            + usage.cache_read_input_tokens * p.cache_read
            + usage.cache_creation_input_tokens * write
        )
        return _round(micro_usd / _MTOK)

    def llm_entry(
        self,
        model: str,
        usage: Usage,
        *,
        idempotency_key: str,
        provider: str,
        cache_ttl: CacheTtl = "5m",
    ) -> CostEntry:
        return CostEntry(
            kind=CostKind.LLM,
            provider=provider,
            product=model,
            usage=usage,
            usd=self.llm_cost(model, usage, cache_ttl=cache_ttl),
            idempotency_key=idempotency_key,
        )


def _round(value: Decimal) -> Decimal:
    return value.quantize(_MICRO, rounding=ROUND_HALF_UP)
