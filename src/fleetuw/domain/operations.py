"""How the fleet operates: radius of operation, commodities, hazmat, interstate."""

from enum import IntEnum, StrEnum
from typing import Self

from pydantic import Field, model_validator

from fleetuw.domain.common import DomainModel, UsState

LOCAL_MAX_MILES = 49  # local: under 50 miles
INTERMEDIATE_MAX_MILES = 200  # intermediate: 50-200 miles; long haul: over 200


class RadiusBand(StrEnum):
    LOCAL = "LOCAL"
    INTERMEDIATE = "INTERMEDIATE"
    LONG_HAUL = "LONG_HAUL"

    @classmethod
    def from_miles(cls, miles: int) -> "RadiusBand":
        if miles < 0:
            raise ValueError(f"radius must be non-negative, got {miles}")
        if miles <= LOCAL_MAX_MILES:
            return cls.LOCAL
        if miles <= INTERMEDIATE_MAX_MILES:
            return cls.INTERMEDIATE
        return cls.LONG_HAUL


class HazmatClass(IntEnum):
    """US DOT hazard classes (49 CFR 173.2)."""

    EXPLOSIVES = 1
    GASES = 2
    FLAMMABLE_LIQUIDS = 3
    FLAMMABLE_SOLIDS = 4
    OXIDIZERS_ORGANIC_PEROXIDES = 5
    TOXIC_INFECTIOUS = 6
    RADIOACTIVE = 7
    CORROSIVES = 8
    MISCELLANEOUS = 9


class Operations(DomainModel):
    radius_band: RadiusBand
    max_radius_miles: int | None = Field(default=None, ge=0)
    commodities: list[str] = Field(default_factory=list)
    hazmat_classes: list[HazmatClass] = Field(default_factory=list)
    interstate: bool
    operating_states: list[UsState] = Field(default_factory=list)

    @model_validator(mode="after")
    def _band_matches_miles(self) -> Self:
        if self.max_radius_miles is not None:
            expected = RadiusBand.from_miles(self.max_radius_miles)
            if expected is not self.radius_band:
                raise ValueError(
                    f"radius_band {self.radius_band} does not match "
                    f"{self.max_radius_miles} miles ({expected})"
                )
        return self

    @property
    def hauls_hazmat(self) -> bool:
        return bool(self.hazmat_classes)
