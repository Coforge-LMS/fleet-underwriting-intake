"""Intake."""

from pydantic import Field

from fleetuw.contracts.activities.base import Contract, StageInput
from fleetuw.contracts.cost import CostSummary
from fleetuw.contracts.refs import ObjectRef
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import ExtractionPath


class IntakeInput(StageInput):
    manifest_ref: ObjectRef


class IntakeResult(Contract):
    extract_ref: ObjectRef
    path_per_doc: dict[str, ExtractionPath]
    dq_flags: list[DqFlag] = Field(default_factory=list)
    vehicle_count: int = Field(ge=0)
    driver_count: int = Field(ge=0)
    cost: CostSummary = Field(default_factory=CostSummary)
