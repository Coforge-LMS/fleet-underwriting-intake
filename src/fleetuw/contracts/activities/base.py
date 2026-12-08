"""The run coordinates every stage input carries."""

from pydantic import BaseModel, ConfigDict, Field

from fleetuw.contracts.idempotency import WHOLE_STAGE, idempotency_key


class Contract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class StageInput(Contract):
    submission_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    item: str = WHOLE_STAGE

    @property
    def idempotency_key(self) -> str:
        return idempotency_key(self.submission_id, self.stage, self.item)
