"""Document ports: identify an ACORD form edition and extract its fields."""

from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from fleetuw.contracts.cost import CostEntry, CostSummary
from fleetuw.domain.acord import AcordFormSpec, FormEdition
from fleetuw.domain.extract import ExtractionPath, FieldProvenance


class PdfVariant(StrEnum):
    FILLABLE = "fillable"
    FLATTENED = "flattened"
    SCANNED = "scanned"


class IdentifyMethod(StrEnum):
    ACROFORM_FIELD = "acroform_field"
    PRINTED_TEXT = "printed_text"
    LLM = "llm"


class FormIdentification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    edition: FormEdition | None
    acord: bool = Field(
        default=True,
        description="False when the PDF is not an ACORD form at all (loss run, letter); "
        "edition=None with acord=True is an ACORD form of an unregistered edition",
    )
    variant: PdfVariant
    method: IdentifyMethod | None
    page_count: int = Field(ge=1)
    confidence: float = Field(ge=0, le=1)
    cost: CostSummary = Field(default_factory=CostSummary)
    cost_entries: list[CostEntry] = Field(
        default_factory=list, description="Ledger entries behind ``cost`` (LLM fallback only)"
    )


class DocumentExtraction(BaseModel):
    """Values one document contributed, keyed by ``SubmissionExtract.flatten()`` paths."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: ExtractionPath
    values: dict[str, Any]
    provenance: dict[str, FieldProvenance]
    cost: CostSummary = Field(default_factory=CostSummary)
    cost_entries: list[CostEntry] = Field(default_factory=list)
    errors: list[str] = Field(
        default_factory=list, description="Values that could not be read (format errors, refusals)"
    )


class ExtractionFailedError(RuntimeError):
    """One extraction path produced nothing usable (refusal, truncation, no text layer).

    Carries the cost of the attempt so a cascade that recovers still bills it.
    """

    def __init__(self, message: str, *, cost_entries: list[CostEntry] | None = None) -> None:
        super().__init__(message)
        self.cost_entries = list(cost_entries or [])


@runtime_checkable
class FormIdentifier(Protocol):
    async def identify(
        self, pdf: bytes, *, filename: str | None = None, idempotency_key: str | None = None
    ) -> FormIdentification:
        """``idempotency_key`` keys the LLM fallback's cost entry."""
        ...


@runtime_checkable
class DocumentExtractor(Protocol):
    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction: ...
