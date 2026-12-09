"""Loss runs: incurred, loss ratio, and term invariants."""

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fleetuw.domain.loss import LossPeriod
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
