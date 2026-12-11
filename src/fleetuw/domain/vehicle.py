"""Vehicles on the schedule (ACORD 129)."""

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field

from fleetuw.domain.common import DomainModel, Money, UsState
from fleetuw.domain.vin import normalise_vin
from fleetuw.domain.vin import vin_issues as _vin_issues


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
    def vin_issues(self) -> list[str]:
        return _vin_issues(self.vin)
