"""Stage failures: the serializable description, and the base of the non-retryable ones."""

from pydantic import BaseModel, ConfigDict, Field


class PermanentStageError(Exception):
    """An agent cannot succeed on this input: no retries, the stage parks for an operator."""


class StageError(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    type: str = Field(min_length=1, description="Exception / failure class name")
    message: str
    retryable: bool
    details: dict[str, str] = Field(default_factory=dict)
