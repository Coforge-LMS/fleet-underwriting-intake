"""Loss history math: incurred, loss ratio, frequency and severity."""

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fleetuw.domain.loss import LossPeriod, summarise_losses
from tests.support.personas import AS_OF


def _period(
    year: int, premium: str, paid: str, outstanding: str, claims: int, pus: int = 10
) -> LossPeriod:
    return LossPeriod(
        carrier="Prior Mutual",
        policy_effective=date(year, 1, 1),
        policy_expiration=date(year + 1, 1, 1),
        earned_premium=Decimal(premium),
        paid=Decimal(paid),
        outstanding=Decimal(outstanding),
        claim_count=claims,
        power_units=pus,
        valued_as_of=AS_OF,
    )


def test_incurred_is_paid_plus_outstanding() -> None:
    p = _period(2025, "100000", "30000", "15000", 2)
    assert p.incurred == Decimal("45000")
    assert p.loss_ratio == Decimal("0.4500")


def test_zero_premium_has_no_loss_ratio() -> None:
    assert _period(2025, "0", "0", "0", 0).loss_ratio is None


def test_three_year_summary_uses_totals_not_average_of_ratios() -> None:
    periods = [
        _period(2023, "100000", "10000", "0", 1),
        _period(2024, "200000", "150000", "0", 3),
        _period(2025, "100000", "20000", "20000", 2),
        _period(2022, "100000", "900000", "0", 9),  # older than 3 years: excluded
    ]
    s = summarise_losses(periods, years=3, as_of=AS_OF)
    assert s.years_included == 3
    assert s.earned_premium == Decimal("400000")
    assert s.incurred == Decimal("200000")
    assert s.loss_ratio == Decimal("0.5000")
    assert s.claim_count == 6
    # 10 PUs x 3 one-year terms = 30 PU-years
    assert s.frequency_per_pu_year == Decimal("0.2000")
    assert s.severity == Decimal("33333.33")


def test_summary_without_claims_has_no_severity() -> None:
    s = summarise_losses([_period(2025, "50000", "0", "0", 0)], as_of=AS_OF)
    assert s.severity is None
    assert s.loss_ratio == Decimal("0.0000")
    assert s.frequency_per_pu_year == Decimal("0.0000")


def test_empty_history() -> None:
    s = summarise_losses([], as_of=AS_OF)
    assert s.years_included == 0
    assert s.loss_ratio is None
    assert s.frequency_per_pu_year is None


def test_partial_terms_count_as_fractional_exposure() -> None:
    p = LossPeriod(
        carrier="X",
        policy_effective=date(2026, 1, 1),
        policy_expiration=date(2027, 1, 1),
        earned_premium=Decimal("50000"),
        paid=Decimal("0"),
        outstanding=Decimal("0"),
        claim_count=1,
        power_units=10,
        valued_as_of=date(2026, 7, 2),  # half the term has run
    )
    assert p.pu_years == Decimal("4.9863")  # 10 x 182/365


@pytest.mark.parametrize(
    ("field", "value"),
    [("paid", "-1"), ("outstanding", "-1"), ("earned_premium", "-1")],
)
def test_money_fields_are_non_negative(field: str, value: str) -> None:
    data = _period(2025, "1", "0", "0", 0).model_dump()
    data[field] = Decimal(value)
    with pytest.raises(ValueError, match=field):
        LossPeriod.model_validate(data)


def test_dates_must_be_ordered() -> None:
    data = _period(2025, "1", "0", "0", 0).model_dump()
    data["policy_expiration"] = date(2024, 1, 1)
    with pytest.raises(ValueError, match="policy_expiration"):
        LossPeriod.model_validate(data)
    data = _period(2025, "1", "0", "0", 0).model_dump()
    data["valued_as_of"] = date(2024, 6, 1)
    with pytest.raises(ValueError, match="valued_as_of"):
        LossPeriod.model_validate(data)


money = st.decimals(min_value=0, max_value=10_000_000, places=2, allow_nan=False)


@given(paid=money, outstanding=money)
def test_paid_never_exceeds_incurred(paid: Decimal, outstanding: Decimal) -> None:
    p = _period(2025, "100000", str(paid), str(outstanding), 1)
    assert p.paid <= p.incurred
