"""Prices per model, and the cost of one LLM call.

LLM prices are USD per million tokens (MTok). A call's cost is::

    (input + cache read + cache write) x in + output x out

None of the configured models has prompt caching, so cached tokens (if a provider ever
reports any) are priced at the input rate: an overestimate, never a silent zero. Give them
their own rates when a model with caching is added. Results are rounded half-up to 6 decimal
places (micro-dollars), the precision of ``contracts.cost.Usd``.
"""

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field

from fleetuw.contracts.cost import CostEntry, CostKind, Usage

_MTOK = Decimal(1_000_000)
_MICRO = Decimal("0.000001")


class PricingError(LookupError):
    pass


class ModelPrice(BaseModel):
    """USD per million tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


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

    def llm_cost(self, model: str, usage: Usage) -> Decimal:
        p = self.model(model)
        prompt = (
            usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
        )
        return _round((prompt * p.input + usage.output_tokens * p.output) / _MTOK)

    def llm_entry(
        self, model: str, usage: Usage, *, idempotency_key: str, provider: str
    ) -> CostEntry:
        return CostEntry(
            kind=CostKind.LLM,
            provider=provider,
            product=model,
            usage=usage,
            usd=self.llm_cost(model, usage),
            idempotency_key=idempotency_key,
        )


def _round(value: Decimal) -> Decimal:
    return value.quantize(_MICRO, rounding=ROUND_HALF_UP)
