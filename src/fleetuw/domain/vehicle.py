"""Vehicles on the schedule (ACORD 129) and FHWA weight classes."""

from enum import IntEnum, StrEnum
from typing import Annotated, Final

from pydantic import AfterValidator, Field

from fleetuw.domain.common import DomainModel, Money, UsState
from fleetuw.domain.vin import is_valid_vin, normalise_vin
from fleetuw.domain.vin import vin_issues as _vin_issues

CDL_GVWR_THRESHOLD_LB: Final = 26_001
"""A single vehicle at or above this GVWR needs a CDL (49 CFR 383.91)."""


class WeightCategory(StrEnum):
    LIGHT = "light"
    MEDIUM = "medium"
    HEAVY = "heavy"


class VehicleClass(IntEnum):
    """FHWA vehicle class by GVWR. Class 8 is a heavy tractor."""

    C1 = 1
    C2 = 2
    C3 = 3
    C4 = 4
    C5 = 5
    C6 = 6
    C7 = 7
    C8 = 8

    @property
    def weight_category(self) -> WeightCategory:
        if self <= 2:
            return WeightCategory.LIGHT
        if self <= 6:
            return WeightCategory.MEDIUM
        return WeightCategory.HEAVY


# Upper GVWR bound (inclusive, lb) per class; class 8 is open-ended.
GVWR_CLASS_UPPER_BOUNDS: Final[tuple[tuple[VehicleClass, int], ...]] = (
    (VehicleClass.C1, 6_000),
    (VehicleClass.C2, 10_000),
    (VehicleClass.C3, 14_000),
    (VehicleClass.C4, 16_000),
    (VehicleClass.C5, 19_500),
    (VehicleClass.C6, 26_000),
    (VehicleClass.C7, 33_000),
)


def vehicle_class_for_gvwr(gvwr_lb: int) -> VehicleClass:
    if gvwr_lb <= 0:
        raise ValueError(f"GVWR must be positive, got {gvwr_lb}")
    for cls, upper in GVWR_CLASS_UPPER_BOUNDS:
        if gvwr_lb <= upper:
            return cls
    return VehicleClass.C8


class BodyType(StrEnum):
    TRACTOR = "TRACTOR"
    STRAIGHT_TRUCK = "STRAIGHT_TRUCK"
    BOX_TRUCK = "BOX_TRUCK"
    DUMP = "DUMP"
    TANKER = "TANKER"
    FLATBED = "FLATBED"
    PICKUP = "PICKUP"
    VAN = "VAN"
    TRAILER = "TRAILER"
    OTHER = "OTHER"


NON_POWER_UNITS: Final = frozenset({BodyType.TRAILER})

Vin = Annotated[str, AfterValidator(normalise_vin)]


class Vehicle(DomainModel):
    """One scheduled vehicle. Only the VIN is required: missing values become DQ flags."""

    vin: Vin
    model_year: int | None = Field(default=None, ge=1980, le=2100)
    make: str | None = None
    model: str | None = None
    body_type: BodyType | None = None
    gvwr_lb: int | None = Field(default=None, gt=0, le=200_000)
    cost_new: Money | None = None
    stated_amount: Money | None = None
    garaging_state: UsState | None = None
    garaging_postal_code: str | None = Field(default=None, pattern=r"^\d{5}(?:-\d{4})?$")

    @property
    def vin_valid(self) -> bool:
        return is_valid_vin(self.vin)

    @property
    def vin_issues(self) -> list[str]:
        return _vin_issues(self.vin)

    @property
    def vehicle_class(self) -> VehicleClass | None:
        return None if self.gvwr_lb is None else vehicle_class_for_gvwr(self.gvwr_lb)

    @property
    def requires_cdl(self) -> bool | None:
        return None if self.gvwr_lb is None else self.gvwr_lb >= CDL_GVWR_THRESHOLD_LB

    @property
    def is_power_unit(self) -> bool:
        """Self-propelled. An unknown body type is assumed to be a power unit."""
        return self.body_type not in NON_POWER_UNITS

    def age_in(self, year: int) -> int:
        if self.model_year is None:
            raise ValueError(f"vehicle {self.vin} has no model year")
        return max(0, year - self.model_year)
