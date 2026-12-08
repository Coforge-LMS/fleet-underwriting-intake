"""Pricing math: usage (input, output, cache read/write) x config/pricing.yaml."""

from decimal import Decimal

import pytest

from fleetuw.contracts.cost import CostEntry, CostKind, CostSummary, Usage
from fleetuw.cost.pricing import ModelPrice, Pricing, PricingError
from tests.support.paths import CONFIG


def _pricing() -> Pricing:
    return Pricing(
        models={
            "claude-sonnet-5-5": ModelPrice(
                input=Decimal("2"),
                output=Decimal("10"),
                cache_read=Decimal("0.10"),
                cache_write_5m=Decimal("2.50"),
                cache_write_1h=Decimal("4"),
            ),
            "claude-haiku-5-5": ModelPrice(
                input=Decimal("0.10"),
                output=Decimal("0.50"),
                cache_read=Decimal("0.01"),
                cache_write_5m=Decimal("0.125"),
                cache_write_1h=Decimal("0.20"),
                long_context_threshold=100_000,
                long_context_input=Decimal("0.50"),
                long_context_output=Decimal("2.50"),
            ),
        },
    )


def test_input_and_output_tokens_are_priced_per_million() -> None:
    usd = _pricing().llm_cost("claude-sonnet-5-5", Usage(input_tokens=1_000, output_tokens=500))
    assert usd == Decimal("0.007000")  # 1000x2e-6 + 500x10e-6


def test_cache_reads_and_writes_use_their_own_rates() -> None:
    usage = Usage(
        input_tokens=200,
        output_tokens=100,
        cache_read_input_tokens=10_000,
        cache_creation_input_tokens=4_000,
    )
    usd = _pricing().llm_cost("claude-sonnet-5-5", usage)
    # 200x2 + 100x10 + 10000x0.10 + 4000x2.50 = 400 + 1000 + 1000 + 10000 = 12400 µ$
    assert usd == Decimal("0.012400")


def test_one_hour_cache_writes_are_priced_separately() -> None:
    usage = Usage(cache_creation_input_tokens=1_000)
    pricing = _pricing()
    assert pricing.llm_cost("claude-sonnet-5-5", usage, cache_ttl="1h") == Decimal("0.004000")
    assert pricing.llm_cost("claude-sonnet-5-5", usage) == Decimal("0.002500")


def test_long_context_tier_applies_above_the_threshold() -> None:
    pricing = _pricing()
    short = pricing.llm_cost("claude-haiku-5-5", Usage(input_tokens=100_000, output_tokens=1_000))
    long_ = pricing.llm_cost("claude-haiku-5-5", Usage(input_tokens=100_001, output_tokens=1_000))
    assert short == Decimal("0.010500")  # 100000x0.10 + 1000x0.50
    assert long_ == Decimal("0.052501")  # 100001x0.50 + 1000x2.50 (rounded to 6 dp)


def test_prompt_size_for_the_tier_counts_cached_tokens() -> None:
    # Total prompt = uncached + cache read + cache write; 60k + 50k crosses 100k.
    usage = Usage(input_tokens=60_000, cache_read_input_tokens=50_000)
    usd = _pricing().llm_cost("claude-haiku-5-5", usage)
    assert usd == Decimal("0.030500")  # 60000x0.50 + 50000x0.01


def test_costs_round_half_up_to_six_decimals() -> None:
    usd = _pricing().llm_cost("claude-haiku-5-5", Usage(input_tokens=5))  # 5 x 0.1e-6 = 5e-7
    assert usd == Decimal("0.000001")


def test_unknown_model_is_an_error() -> None:
    with pytest.raises(PricingError, match="no price for model"):
        _pricing().llm_cost("claude-unknown", Usage())


def test_llm_entry_helper() -> None:
    pricing = _pricing()
    usage = Usage(input_tokens=1_000, output_tokens=500)
    entry = pricing.llm_entry(
        "claude-sonnet-5-5", usage, idempotency_key="SUB-1:intake:a.extract", provider="foundry"
    )
    assert entry == CostEntry(
        kind=CostKind.LLM,
        provider="foundry",
        product="claude-sonnet-5-5",
        usage=usage,
        usd=Decimal("0.007"),
        idempotency_key="SUB-1:intake:a.extract",
    )


def test_repo_pricing_file_loads_and_covers_every_configured_model() -> None:
    pricing = Pricing.from_yaml(CONFIG / "pricing.yaml")
    assert {"claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"} <= pricing.models.keys()
    assert pricing.models["claude-sonnet-5-5"].input == Decimal("2")


def test_cost_summary_totals_cache_tokens() -> None:
    usage = Usage(
        input_tokens=10, output_tokens=5, cache_read_input_tokens=7, cache_creation_input_tokens=3
    )
    e = CostEntry(
        kind=CostKind.LLM,
        provider="foundry",
        product="claude-sonnet-5-5",
        usage=usage,
        usd=Decimal("0.01"),
        idempotency_key="S:intake:x",
    )
    s = CostSummary.of([e, e])
    assert (s.cache_read_input_tokens, s.cache_creation_input_tokens) == (14, 6)
    total = s + s
    assert (total.cache_read_input_tokens, total.cache_creation_input_tokens) == (28, 12)
