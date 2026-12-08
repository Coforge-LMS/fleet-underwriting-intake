"""Drivers (ACORD 127/163), licences and CDL rules.

References: 49 CFR 383.91 (CDL classes), 383.93 (endorsements), 391.11 (minimum age 21 for
interstate commerce; intrastate is set by states, typically 18).
"""

from datetime import date
from enum import StrEnum
from typing import Final

from pydantic import Field, field_validator

from fleetuw.domain.common import DomainModel, UsState
from fleetuw.domain.vehicle import CDL_GVWR_THRESHOLD_LB

TOWED_UNIT_THRESHOLD_LB: Final = 10_000
INTERSTATE_MIN_AGE: Final = 21
INTRASTATE_MIN_AGE: Final = 18


class CdlClass(StrEnum):
    A = "A"
    B = "B"
    C = "C"


# Each class also authorises the classes after it.
_CDL_COVERAGE: Final[dict[CdlClass, frozenset[CdlClass]]] = {
    CdlClass.A: frozenset({CdlClass.A, CdlClass.B, CdlClass.C}),
    CdlClass.B: frozenset({CdlClass.B, CdlClass.C}),
    CdlClass.C: frozenset({CdlClass.C}),
}


class Endorsement(StrEnum):
    HAZMAT = "H"
    TANKER = "N"
    PASSENGER = "P"
    SCHOOL_BUS = "S"
    DOUBLES_TRIPLES = "T"
    TANKER_HAZMAT = "X"


HAZMAT_ENDORSEMENTS: Final = frozenset({Endorsement.HAZMAT, Endorsement.TANKER_HAZMAT})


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


def minimum_age(*, interstate: bool) -> int:
    return INTERSTATE_MIN_AGE if interstate else INTRASTATE_MIN_AGE


def required_cdl_class(
    gvwr_lb: int,
    *,
    gcwr_lb: int | None = None,
    towed_gvwr_lb: int | None = None,
    hazmat_placarded: bool = False,
    passengers: int = 0,
) -> CdlClass | None:
    """Lowest CDL class needed to operate a vehicle or combination, or ``None`` if none."""
    if (
        gcwr_lb is not None
        and towed_gvwr_lb is not None
        and gcwr_lb >= CDL_GVWR_THRESHOLD_LB
        and towed_gvwr_lb > TOWED_UNIT_THRESHOLD_LB
    ):
        return CdlClass.A
    if gvwr_lb >= CDL_GVWR_THRESHOLD_LB:
        return CdlClass.B
    if hazmat_placarded or passengers >= 16:
        return CdlClass.C
    return None


def cdl_covers(held: CdlClass | None, needed: CdlClass | None) -> bool:
    if needed is None:
        return True
    return held is not None and needed in _CDL_COVERAGE[held]


def driver_issues(
    driver: Driver,
    *,
    gvwr_lb: int,
    interstate: bool,
    as_of: date,
    gcwr_lb: int | None = None,
    towed_gvwr_lb: int | None = None,
    hazmat_placarded: bool = False,
) -> list[str]:
    """Hard eligibility problems for a driver assigned to the given vehicle/operation.

    Codes: ``under_min_age``, ``license_not_valid``, ``cdl_required``,
    ``cdl_class_insufficient``, ``hazmat_endorsement_missing``. Underwriting appetite
    (experience, violations, points) is decided by the rules, not here.
    """
    issues: list[str] = []
    if driver.date_of_birth is not None and driver.age_on(as_of) < minimum_age(
        interstate=interstate
    ):
        issues.append("under_min_age")

    lic = driver.license
    if lic is not None and lic.status is not LicenseStatus.VALID:
        issues.append("license_not_valid")
        return issues

    needed = required_cdl_class(
        gvwr_lb, gcwr_lb=gcwr_lb, towed_gvwr_lb=towed_gvwr_lb, hazmat_placarded=hazmat_placarded
    )
    held = lic.cdl_class if lic else None
    if needed is not None and held is None:
        issues.append("cdl_required")
    elif not cdl_covers(held, needed):
        issues.append("cdl_class_insufficient")

    if hazmat_placarded and not (lic and HAZMAT_ENDORSEMENTS & set(lic.endorsements)):
        issues.append("hazmat_endorsement_missing")
    return issues
