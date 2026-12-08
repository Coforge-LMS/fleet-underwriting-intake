"""``config/seed/scenarios.yaml``: personas, their traits and expected decisions."""

import hashlib
import random
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetuw.domain.carrier import AuthorityStatus, BasicCategory, CarrierProfile, SafetyRating
from fleetuw.domain.common import UsState
from fleetuw.domain.decision import Authority, Outcome
from fleetuw.domain.driver import LicenseStatus
from fleetuw.domain.violations import AcdCode
from fleetuw.ports.documents import PdfVariant


class _Spec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Carrier(_Spec):
    name: str
    naic: str


class BrokerSpec(_Spec):
    code: str
    name: str
    contact: str
    email: str
    phone: str
    licensed_states: list[UsState]


class CsaSpec(_Spec):
    profile: CarrierProfile = CarrierProfile.GENERAL
    percentiles: dict[BasicCategory, float | None] = Field(default_factory=dict)
    authority_status: AuthorityStatus = AuthorityStatus.ACTIVE
    safety_rating: SafetyRating = SafetyRating.SATISFACTORY


class LossSpec(_Spec):
    years: int = Field(ge=1, le=5)
    loss_ratio: Decimal = Field(ge=0, le=3)


class MvrBehaviour(_Spec):
    """How the SambaSafety mock treats this driver's licence."""

    pending_polls: int = Field(default=0, ge=0, description="Polls answered 'pending'")
    error_burst: int = Field(default=0, ge=0, description="503s before the order succeeds")


class ViolationSpec(_Spec):
    acd: AcdCode
    months_ago: int = Field(ge=0, le=60)


class DriverOverride(_Spec):
    index: int = Field(ge=0)
    violations: list[ViolationSpec] = Field(default_factory=list)
    license_status: LicenseStatus | None = None


class Defects(_Spec):
    declared_vehicles: int | None = Field(default=None, ge=0)
    bad_check_digit_vehicle: int | None = Field(default=None, ge=0)


class Expected(_Spec):
    outcome: Outcome
    authority: Authority
    route_to: Authority | None = None
    reason_codes: list[str] = Field(default_factory=list)
    dq_flags: list[str] = Field(default_factory=list)
    excluded_drivers: list[str] = Field(default_factory=list)
    e2e: list[int] = Field(default_factory=list)
    notes: str = ""


class PersonaSpec(_Spec):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    submission_id: str = Field(pattern=r"^SUB-\d{4}-\d{4}$")
    broker: str
    inbox_variant: PdfVariant = PdfVariant.FILLABLE
    received_days_ago: int = Field(default=1, ge=0)
    duplicate_of: str | None = None
    legal_name: str | None = None
    state: UsState | None = None
    city: str | None = None
    power_units: int | None = Field(default=None, ge=1)
    drivers: int | None = Field(default=None, ge=1)
    radius_miles: int | None = Field(default=None, ge=0)
    commodities: list[str] = Field(default_factory=list)
    hazmat_classes: list[int] = Field(default_factory=list)
    operating_states: list[UsState] = Field(default_factory=list)
    csa: CsaSpec = Field(default_factory=CsaSpec)
    loss: LossSpec | None = None
    mvr: MvrBehaviour = Field(default_factory=MvrBehaviour)
    violation_rate: float = Field(default=0.0, ge=0, le=1)
    driver_overrides: list[DriverOverride] = Field(default_factory=list)
    defects: Defects = Field(default_factory=Defects)
    vendor_outage: bool = False
    golden: bool = True
    expected: Expected | None = None

    @model_validator(mode="after")
    def _complete(self) -> Self:
        if self.duplicate_of is None:
            missing = [
                n
                for n in (
                    "legal_name",
                    "state",
                    "city",
                    "power_units",
                    "drivers",
                    "radius_miles",
                    "loss",
                )
                if getattr(self, n) is None
            ]
            if missing:
                raise ValueError(f"persona {self.id}: missing {missing}")
        return self


class BackgroundSpec(_Spec):
    count: int = Field(ge=0)
    first_submission: int = Field(ge=1)
    power_units: tuple[int, int]
    drivers_per_pu: tuple[float, float]
    states: list[UsState]
    radius_weights: dict[Literal["LOCAL", "INTERMEDIATE", "LONG_HAUL"], float]
    violation_rate: float = Field(ge=0, le=1)
    loss_ratio: tuple[Decimal, Decimal]


class DistributionSpec(_Spec):
    vehicles: tuple[int, int]
    drivers: tuple[int, int]
    violation_rate: tuple[float, float]
    fleet_size_share: dict[Literal["small"], tuple[float, float]]
    radius_share: dict[Literal["LOCAL", "INTERMEDIATE", "LONG_HAUL"], tuple[float, float]]


class ScenarioSet(_Spec):
    version: int
    seed: int
    as_of: date
    effective_date: date
    carrier: Carrier
    brokers: list[BrokerSpec]
    personas: list[PersonaSpec]
    background: BackgroundSpec
    distribution: DistributionSpec

    @model_validator(mode="after")
    def _references(self) -> Self:
        brokers = {b.code for b in self.brokers}
        ids = [p.id for p in self.personas]
        sids = [p.submission_id for p in self.personas]
        if len(set(ids)) != len(ids) or len(set(sids)) != len(sids):
            raise ValueError("persona ids and submission ids must be unique")
        for p in self.personas:
            if p.broker not in brokers:
                raise ValueError(f"persona {p.id}: unknown broker {p.broker}")
            if p.duplicate_of is not None and p.duplicate_of not in ids[: ids.index(p.id)]:
                raise ValueError(f"persona {p.id}: duplicate_of must name an earlier persona")
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> "ScenarioSet":
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def broker(self, code: str) -> BrokerSpec:
        return next(b for b in self.brokers if b.code == code)

    def persona(self, persona_id: str) -> PersonaSpec:
        return next(p for p in self.personas if p.id == persona_id)


def sub_seed(seed: int, *parts: object) -> int:
    """A stable 63-bit seed for a named stream (never Python's salted ``hash``)."""
    digest = hashlib.sha256(":".join([str(seed), *map(str, parts)]).encode()).digest()
    return int.from_bytes(digest[:8], "big") >> 1


def sub_rng(seed: int, *parts: object) -> random.Random:
    return random.Random(sub_seed(seed, *parts))  # noqa: S311 - synthetic data
