"""Drivers (ACORD 127/163) and their licences.

References: 49 CFR 383.91 (CDL classes), 383.93 (endorsements).
"""

from datetime import date
from enum import StrEnum

from pydantic import Field, field_validator

from fleetuw.domain.common import DomainModel, UsState


class CdlClass(StrEnum):
    A = "A"
    B = "B"
    C = "C"


class Endorsement(StrEnum):
    HAZMAT = "H"
    TANKER = "N"
    PASSENGER = "P"
    SCHOOL_BUS = "S"
    DOUBLES_TRIPLES = "T"
    TANKER_HAZMAT = "X"


class LicenseStatus(StrEnum):
    VALID = "VALID"
    SUSPENDED = "SUSPENDED"
    REVOKED = "REVOKED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    DISQUALIFIED = "DISQUALIFIED"


class License(DomainModel):
    number: str = Field(min_length=1, max_length=25)
    state: UsState
    cdl_class: CdlClass | None = None
    endorsements: list[Endorsement] = Field(default_factory=list)
    restrictions: list[str] = Field(default_factory=list)
    status: LicenseStatus = LicenseStatus.VALID
    issued_on: date | None = None
    expires_on: date | None = None

    @field_validator("endorsements")
    @classmethod
    def _dedupe_endorsements(cls, v: list[Endorsement]) -> list[Endorsement]:
        return sorted(set(v), key=lambda e: e.value)


class Driver(DomainModel):
    driver_id: str = Field(min_length=1, description="Stable id within the submission (D01…)")
    first_name: str | None = None
    last_name: str | None = None
    date_of_birth: date | None = None
    license: License | None = None
    hire_date: date | None = None
    years_commercial_experience: int | None = Field(default=None, ge=0, le=70)

    @field_validator("date_of_birth")
    @classmethod
    def _not_in_future(cls, v: date | None) -> date | None:
        if v is not None and v > date.today():
            raise ValueError("date_of_birth is in the future")
        return v

    @property
    def full_name(self) -> str:
        return " ".join(p for p in (self.first_name, self.last_name) if p)

    def age_on(self, as_of: date) -> int:
        if self.date_of_birth is None:
            raise ValueError(f"driver {self.driver_id} has no date of birth")
        return age_on(self.date_of_birth, as_of)

    def years_licensed(self, as_of: date) -> int | None:
        if self.license is None or self.license.issued_on is None:
            return None
        return age_on(self.license.issued_on, as_of)


def age_on(born: date, as_of: date) -> int:
    """Whole years between ``born`` and ``as_of`` (a 29 Feb birthday ages on 1 Mar)."""
    before_birthday = (as_of.month, as_of.day) < (born.month, born.day)
    return as_of.year - born.year - int(before_birthday)
