"""Loss history (mocked workflow #3): per-term loss runs and multi-year summaries.

- incurred = paid + outstanding reserves
- loss ratio = Σ incurred ÷ Σ earned premium (totals, never an average of yearly ratios)
- frequency = claims ÷ power-unit-years of exposure
- severity = Σ incurred ÷ claims
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from fleetuw.domain.common import DomainModel, Money, cents, ratio

_DAYS_PER_YEAR = Decimal("365.25")
_DAYS_PER_EARNED_YEAR = Decimal(365)


class LossPeriod(DomainModel):
    """One policy term from a prior carrier's loss run."""

    carrier: str
    policy_effective: date
    policy_expiration: date
    earned_premium: Money
    paid: Money
    outstanding: Money
    claim_count: int = Field(ge=0)
    power_units: int = Field(ge=0)
    valued_as_of: date

    @model_validator(mode="after")
    def _dates_in_order(self) -> Self:
        if self.policy_expiration <= self.policy_effective:
            raise ValueError("policy_expiration must be after policy_effective")
        if self.valued_as_of < self.policy_effective:
            raise ValueError("valued_as_of must not be before policy_effective")
        return self

    @property
    def incurred(self) -> Decimal:
        return self.paid + self.outstanding

    @property
    def loss_ratio(self) -> Decimal | None:
        return ratio(self.incurred, self.earned_premium)

    @property
    def term_years(self) -> Decimal:
        """Term length rounded to whole months, so a leap-year annual term is exactly 1."""
        days = (self.policy_expiration - self.policy_effective).days
        months = round(Decimal(days) / _DAYS_PER_YEAR * 12)
        return Decimal(months) / 12

    @property
    def pu_years(self) -> Decimal:
        """Power-unit-years of exposure earned by ``valued_as_of``, to 4 places."""
        term_days = (self.policy_expiration - self.policy_effective).days
        elapsed = (min(self.valued_as_of, self.policy_expiration) - self.policy_effective).days
        if elapsed == term_days:
            exposure = self.term_years
        else:
            exposure = Decimal(elapsed) / _DAYS_PER_EARNED_YEAR
        return (self.power_units * exposure).quantize(Decimal("0.0001"))


class LossSummary(DomainModel):
    years_included: int
    earned_premium: Decimal
    incurred: Decimal
    paid: Decimal
    claim_count: int
    pu_years: Decimal
    loss_ratio: Decimal | None
    frequency_per_pu_year: Decimal | None
    severity: Decimal | None


def summarise_losses(periods: Iterable[LossPeriod], *, years: int = 3, as_of: date) -> LossSummary:
    """Summarise the ``years`` most recent terms that started on or before ``as_of``."""
    eligible = sorted(
        (p for p in periods if p.policy_effective <= as_of),
        key=lambda p: p.policy_effective,
        reverse=True,
    )[:years]
    premium = sum((p.earned_premium for p in eligible), Decimal(0))
    incurred = sum((p.incurred for p in eligible), Decimal(0))
    paid = sum((p.paid for p in eligible), Decimal(0))
    claims = sum(p.claim_count for p in eligible)
    pu_years = sum((p.pu_years for p in eligible), Decimal(0))
    return LossSummary(
        years_included=len(eligible),
        earned_premium=premium,
        incurred=incurred,
        paid=paid,
        claim_count=claims,
        pu_years=pu_years,
        loss_ratio=ratio(incurred, premium) if eligible else None,
        frequency_per_pu_year=ratio(Decimal(claims), pu_years) if eligible else None,
        severity=cents(incurred / claims) if claims else None,
    )
