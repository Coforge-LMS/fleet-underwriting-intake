"""Pricing math: usage (input, output, cached) x config/pricing.yaml."""

from decimal import Decimal

import pytest

from fleetuw.contracts.cost import CostEntry, CostKind, CostSummary, Usage
from fleetuw.cost.pricing import ModelPrice, Pricing, PricingError
from tests.support.llm import QWEN
from tests.support.paths import CONFIG


def _pricing() -> Pricing:
    return Pricing(
        models={
            "big-model": ModelPrice(input=Decimal("2"), output=Decimal("10")),
            "small-model": ModelPrice(input=Decimal("0.10"), output=Decimal("0.50")),
        },
    )


def test_input_and_output_tokens_are_priced_per_million() -> None:
    usd = _pricing().llm_cost("big-model", Usage(input_tokens=1_000, output_tokens=500))
    assert usd == Decimal("0.007000")  # 1000x2e-6 + 500x10e-6


def test_cached_tokens_are_priced_at_the_input_rate() -> None:
    usage = Usage(
        input_tokens=200,
        output_tokens=100,
        cache_read_input_tokens=10_000,
        cache_creation_input_tokens=4_000,
    )
    usd = _pricing().llm_cost("big-model", usage)
    # (200 + 10000 + 4000) x 2 + 100 x 10 = 28400 + 1000 = 29400 µ$
    assert usd == Decimal("0.029400")


def test_costs_round_half_up_to_six_decimals() -> None:
    usd = _pricing().llm_cost("small-model", Usage(input_tokens=5))  # 5 x 0.1e-6 = 5e-7
    assert usd == Decimal("0.000001")


def test_unknown_model_is_an_error() -> None:
    with pytest.raises(PricingError, match="no price for model"):
        _pricing().llm_cost("unknown-model", Usage())


def test_llm_entry_helper() -> None:
    pricing = _pricing()
    usage = Usage(input_tokens=1_000, output_tokens=500)
    entry = pricing.llm_entry(
        "big-model", usage, idempotency_key="SUB-1:intake:a.extract", provider="ollama"
    )
    assert entry == CostEntry(
        kind=CostKind.LLM,
        provider="ollama",
        product="big-model",
        usage=usage,
        usd=Decimal("0.007"),
        idempotency_key="SUB-1:intake:a.extract",
    )


def test_repo_pricing_file_prices_local_qwen_at_zero() -> None:
    pricing = Pricing.from_yaml(CONFIG / "pricing.yaml")
    assert QWEN in pricing.models
    usage = Usage(input_tokens=50_000, output_tokens=10_000)
    assert pricing.llm_cost(QWEN, usage) == Decimal(0)


def test_cost_summary_totals_cache_tokens() -> None:
    usage = Usage(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=7, cache_creation_input_tokens=3
    )
    e = CostEntry(
        kind=CostKind.LLM,
        provider="ollama",
        product="big-model",
        usage=usage,
        usd=Decimal("0.01"),
        idempotency_key="S:intake:x",
    )
    s = CostSummary.of([e, e])
    assert (s.cache_read_input_tokens, s.cache_creation_input_tokens) == (14, 6)
