"""Loss history: per-term loss runs (incurred = paid + outstanding reserves)."""

from datetime import date
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from fleetuw.domain.common import DomainModel, Money, ratio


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
