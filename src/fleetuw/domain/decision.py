"""Underwriting decisions, reason codes, authority levels and the human UW decision."""

from enum import StrEnum
from typing import Annotated, Final, Self

from pydantic import Field, StringConstraints, model_validator

from fleetuw.domain.common import DomainModel, Money, SemVer


class Outcome(StrEnum):
    QUOTE = "QUOTE"
    REFER = "REFER"
    DECLINE = "DECLINE"


_PRECEDENCE: Final = {Outcome.QUOTE: 0, Outcome.REFER: 1, Outcome.DECLINE: 2}


def combine_outcomes(*outcomes: Outcome) -> Outcome:
    """Finalize precedence: DECLINE > REFER > QUOTE."""
    if not outcomes:
        raise ValueError("combine_outcomes needs at least one outcome")
    return max(outcomes, key=_PRECEDENCE.__getitem__)


class Authority(StrEnum):
    """Who may approve: the system (AUTO) or an underwriter level, lowest first."""

    AUTO = "AUTO"
    UW1 = "UW1"
    UW2 = "UW2"
    SENIOR = "SENIOR"

    @property
    def rank(self) -> int:
        return list(Authority).index(self)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank < other.rank

    # StrEnum inherits str's comparisons; route the rest through rank too.
    def __le__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank <= other.rank

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank > other.rank

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank >= other.rank


def highest_authority(*levels: Authority) -> Authority:
    return max(levels, key=lambda a: a.rank)


class ReasonCode(StrEnum):
    """Reason codes the pipeline and the shipped ruleset emit. Rules may add more."""

    CLEARANCE_DUPLICATE = "CLEARANCE_DUPLICATE"
    CLEARANCE_BROKER_NOT_LICENSED = "CLEARANCE_BROKER_NOT_LICENSED"
    KO_PROHIBITED_HAZMAT = "KO_PROHIBITED_HAZMAT"
    KO_NON_ADMITTED_STATE = "KO_NON_ADMITTED_STATE"
    KO_INACTIVE_AUTHORITY = "KO_INACTIVE_AUTHORITY"
    KO_FLEET_SIZE_OUT_OF_BAND = "KO_FLEET_SIZE_OUT_OF_BAND"
    KO_UNSATISFACTORY_RATING = "KO_UNSATISFACTORY_RATING"
    CSA_HOS_ABOVE_THRESHOLD = "CSA_HOS_ABOVE_THRESHOLD"
    CSA_UNSAFE_DRIVING_ABOVE_THRESHOLD = "CSA_UNSAFE_DRIVING_ABOVE_THRESHOLD"
    CSA_CRASH_ABOVE_THRESHOLD = "CSA_CRASH_ABOVE_THRESHOLD"
    CSA_VEHICLE_MAINTENANCE_ABOVE_THRESHOLD = "CSA_VEHICLE_MAINTENANCE_ABOVE_THRESHOLD"
    CSA_CONTROLLED_SUBSTANCES_ABOVE_THRESHOLD = "CSA_CONTROLLED_SUBSTANCES_ABOVE_THRESHOLD"
    CSA_HAZMAT_ABOVE_THRESHOLD = "CSA_HAZMAT_ABOVE_THRESHOLD"
    CSA_DRIVER_FITNESS_ABOVE_THRESHOLD = "CSA_DRIVER_FITNESS_ABOVE_THRESHOLD"
    DRIVER_INELIGIBLE_SHARE_HIGH = "DRIVER_INELIGIBLE_SHARE_HIGH"
    DRIVER_REVIEW_REQUIRED = "DRIVER_REVIEW_REQUIRED"
    VEHICLE_INELIGIBLE_SHARE_HIGH = "VEHICLE_INELIGIBLE_SHARE_HIGH"
    HAZMAT_REVIEW = "HAZMAT_REVIEW"
    LOSS_RATIO_HIGH = "LOSS_RATIO_HIGH"
    DATA_QUALITY_REVIEW = "DATA_QUALITY_REVIEW"
    OUT_OF_AUTHORITY = "OUT_OF_AUTHORITY"
    UW_DECLINED = "UW_DECLINED"


class DqFlag(StrEnum):
    """Data-quality flags raised at intake or by operators. Any DQ flag forces REFER."""

    DQ_VEHICLE_COUNT_MISMATCH = "DQ_VEHICLE_COUNT_MISMATCH"
    DQ_DRIVER_COUNT_MISMATCH = "DQ_DRIVER_COUNT_MISMATCH"
    DQ_INVALID_VIN = "DQ_INVALID_VIN"
    DQ_MISSING_REQUIRED_FIELD = "DQ_MISSING_REQUIRED_FIELD"
    DQ_LOW_CONFIDENCE = "DQ_LOW_CONFIDENCE"
    DQ_UNKNOWN_FORM_EDITION = "DQ_UNKNOWN_FORM_EDITION"
    DQ_STAGE_SKIPPED = "DQ_STAGE_SKIPPED"


Code = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+$")]
"""UPPER_SNAKE reason or flag code (at least two words)."""

SafetyTier = Annotated[str, StringConstraints(pattern=r"^[A-D]$")]


class Decision(DomainModel):
    outcome: Outcome
    reason_codes: list[Code] = Field(default_factory=list)
    route_to: Authority | None = None
    authority: Authority
    premium: Money | None = None
    safety_tier: SafetyTier | None = None
    excluded_drivers: list[str] = Field(default_factory=list)
    ineligible_vehicles: list[str] = Field(default_factory=list)
    dq_flags: list[Code] = Field(default_factory=list)
    rule_release: SemVer

    @model_validator(mode="after")
    def _outcome_invariants(self) -> Self:
        if self.outcome is Outcome.QUOTE and self.premium is None:
            raise ValueError("a QUOTE needs a premium")
        if self.outcome is Outcome.REFER and self.route_to is None:
            raise ValueError("a REFER needs route_to")
        if self.outcome is not Outcome.QUOTE and not self.reason_codes:
            raise ValueError(f"a {self.outcome} needs at least one reason code")
        return self

    @property
    def is_straight_through(self) -> bool:
        return self.outcome is Outcome.QUOTE and self.authority is Authority.AUTO


class UwAction(StrEnum):
    APPROVE = "APPROVE"
    REFER = "REFER"  # escalate to a higher authority
    DECLINE = "DECLINE"


class UwDecision(DomainModel):
    """An underwriter's answer to a referral (the ``uw_decision`` Signal payload)."""

    action: UwAction
    user: str = Field(min_length=1)
    note: str | None = None
    premium_override: Money | None = None
    escalate_to: Authority | None = None

    @model_validator(mode="after")
    def _decline_needs_note(self) -> Self:
        if self.action is UwAction.DECLINE and not self.note:
            raise ValueError("a DECLINE needs a note explaining why")
        return self
