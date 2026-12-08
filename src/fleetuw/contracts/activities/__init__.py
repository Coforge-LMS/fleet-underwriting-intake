"""The intake agent's input and output (claim-check: refs and small summaries only)."""

from fleetuw.contracts.activities.base import StageInput
from fleetuw.contracts.activities.intake import IntakeInput, IntakeResult

__all__ = ["IntakeInput", "IntakeResult", "StageInput"]
