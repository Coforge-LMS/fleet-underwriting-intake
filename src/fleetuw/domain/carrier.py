"""Carrier safety from FMCSA / CSA (SMS): BASIC percentiles, thresholds, authority, OOS rates.

Intervention thresholds follow FMCSA SMS: general property carriers 65 (Unsafe Driving, HOS,
Crash Indicator) and 80 (the rest); hazmat carriers 60/75; passenger carriers 50/65.
A higher percentile is worse. A percentile of ``None`` means insufficient data.
"""

from datetime import date
from enum import StrEnum
from typing import Final, Self

from pydantic import Field, model_validator

from fleetuw.domain.common import DomainModel


class BasicCategory(StrEnum):
    UNSAFE_DRIVING = "UNSAFE_DRIVING"
    CRASH_INDICATOR = "CRASH_INDICATOR"
    HOS_COMPLIANCE = "HOS_COMPLIANCE"
    VEHICLE_MAINTENANCE = "VEHICLE_MAINTENANCE"
    CONTROLLED_SUBSTANCES_ALCOHOL = "CONTROLLED_SUBSTANCES_ALCOHOL"
    HAZMAT_COMPLIANCE = "HAZMAT_COMPLIANCE"
    DRIVER_FITNESS = "DRIVER_FITNESS"


class CarrierProfile(StrEnum):
    GENERAL = "GENERAL"
    HAZMAT = "HAZMAT"
    PASSENGER = "PASSENGER"


_PRIORITY_BASICS: Final = frozenset(
    {BasicCategory.UNSAFE_DRIVING, BasicCategory.HOS_COMPLIANCE, BasicCategory.CRASH_INDICATOR}
)
# (priority BASICs, other BASICs)
_THRESHOLDS: Final[dict[CarrierProfile, tuple[int, int]]] = {
    CarrierProfile.GENERAL: (65, 80),
    CarrierProfile.HAZMAT: (60, 75),
    CarrierProfile.PASSENGER: (50, 65),
}


def intervention_threshold(category: BasicCategory, profile: CarrierProfile) -> int:
    priority, other = _THRESHOLDS[profile]
    return priority if category in _PRIORITY_BASICS else other


class BasicScore(DomainModel):
    category: BasicCategory
    percentile: float | None = Field(default=None, ge=0, le=100)
    threshold: int = Field(ge=0, le=100)

    @property
    def alert(self) -> bool:
        return self.percentile is not None and self.percentile >= self.threshold

    @classmethod
    def with_default_threshold(
        cls, category: BasicCategory, percentile: float | None, profile: CarrierProfile
    ) -> Self:
        return cls(
            category=category,
            percentile=percentile,
            threshold=intervention_threshold(category, profile),
        )


class AuthorityStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    REVOKED = "REVOKED"
    NONE = "NONE"


class SafetyRating(StrEnum):
    SATISFACTORY = "SATISFACTORY"
    CONDITIONAL = "CONDITIONAL"
    UNSATISFACTORY = "UNSATISFACTORY"
    UNRATED = "UNRATED"


class CarrierSafety(DomainModel):
    dot_number: str = Field(pattern=r"^\d{1,8}$")
    mc_number: str | None = None
    legal_name: str
    authority_status: AuthorityStatus
    safety_rating: SafetyRating = SafetyRating.UNRATED
    profile: CarrierProfile = CarrierProfile.GENERAL
    basics: list[BasicScore] = Field(default_factory=list)
    vehicle_oos_rate: float | None = Field(default=None, ge=0, le=1)
    driver_oos_rate: float | None = Field(default=None, ge=0, le=1)
    crashes_24m: int | None = Field(default=None, ge=0)
    power_units: int | None = Field(default=None, ge=0)
    drivers: int | None = Field(default=None, ge=0)
    as_of: date

    @model_validator(mode="after")
    def _unique_basics(self) -> Self:
        cats = [b.category for b in self.basics]
        if len(cats) != len(set(cats)):
            raise ValueError("duplicate BASIC category")
        return self

    def basic(self, category: BasicCategory) -> BasicScore | None:
        return next((b for b in self.basics if b.category is category), None)

    @property
    def basics_above_threshold(self) -> list[BasicScore]:
        return [b for b in self.basics if b.alert]

    @property
    def max_basic_percentile(self) -> float | None:
        scores = [b.percentile for b in self.basics if b.percentile is not None]
        return max(scores) if scores else None

    @property
    def authority_active(self) -> bool:
        return self.authority_status is AuthorityStatus.ACTIVE
