"""``SubmissionExtract``: everything intake reads from a broker package, with provenance.

The extract is the single schema that every extraction path fills (AcroForm, text LLM,
vision LLM, xlsx). Fields are mostly optional on purpose: a value that could not be read is
``None`` and becomes a data-quality flag later, rather than failing intake.

Provenance is keyed by the dotted path that ``flatten()`` produces, e.g.
``vehicles[3].vin`` or ``insured.mailing_address.city``. Field accuracy against ground truth
(E2E-10) compares two ``flatten()`` outputs.
"""

from collections import Counter
from datetime import date
from enum import StrEnum
from typing import Any, Final, Literal, Self

from pydantic import Field, model_validator

from fleetuw.domain.common import DomainModel
from fleetuw.domain.driver import Driver
from fleetuw.domain.operations import Operations
from fleetuw.domain.parties import Insured, Producer
from fleetuw.domain.vehicle import Vehicle

EXTRACT_SCHEMA_VERSION: Final = "1"
_EXCLUDED_FROM_FLATTEN = frozenset({"schema_version", "provenance"})


class ExtractionPath(StrEnum):
    """How a value was obtained. Drives the cost story and accuracy thresholds."""

    ACROFORM = "acroform"  # fillable PDF fields: deterministic, 0 tokens
    TEXT_LLM = "text_llm"  # flattened PDF: text layer + LLM
    VISION_LLM = "vision_llm"  # scanned PDF: page images + LLM
    XLSX = "xlsx"  # driver schedule spreadsheet
    DERIVED = "derived"  # computed from other fields


class DocumentRef(DomainModel):
    form: str = Field(description="ACORD form number ('125') or a document kind ('xlsx')")
    edition: str | None = None
    page: int | None = Field(default=None, ge=1)
    object_key: str | None = None


class FieldProvenance(DomainModel):
    document: DocumentRef
    path: ExtractionPath
    source_field: str | None = Field(default=None, description="AcroForm field name, cell…")
    confidence: float = Field(ge=0, le=1)


class PolicyInfo(DomainModel):
    effective_date: date | None = None
    expiration_date: date | None = None


class SubmissionExtract(DomainModel):
    schema_version: Literal["1"] = "1"
    policy: PolicyInfo = Field(default_factory=PolicyInfo)
    producer: Producer | None = None
    insured: Insured
    operations: Operations | None = None
    vehicles: list[Vehicle] = Field(default_factory=list)
    drivers: list[Driver] = Field(default_factory=list)
    declared_vehicle_count: int | None = Field(default=None, ge=0)
    declared_driver_count: int | None = Field(default=None, ge=0)
    provenance: dict[str, FieldProvenance] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _provenance_paths_exist(self) -> Self:
        if self.provenance:
            known = self.flatten().keys()
            unknown = sorted(set(self.provenance) - known)
            if unknown:
                raise ValueError(f"provenance for unknown or empty paths: {unknown}")
        return self

    def flatten(self) -> dict[str, Any]:
        """Leaf values by dotted path; ``None`` and empty lists are omitted. JSON-mode values."""
        data = self.model_dump(mode="json", exclude=set(_EXCLUDED_FROM_FLATTEN))
        out: dict[str, Any] = {}
        _flatten_into(out, "", data)
        return out

    def provenance_for(self, path: str) -> FieldProvenance | None:
        return self.provenance.get(path)

    def provenance_summary(self) -> dict[ExtractionPath, int]:
        return dict(Counter(p.path for p in self.provenance.values()))

    @property
    def power_unit_count(self) -> int:
        return sum(1 for v in self.vehicles if v.is_power_unit)

    @property
    def vin_set(self) -> set[str]:
        return {v.vin for v in self.vehicles}


def _flatten_into(out: dict[str, Any], prefix: str, value: Any) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten_into(out, f"{prefix}.{k}" if prefix else k, v)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _flatten_into(out, f"{prefix}[{i}]", v)
    elif value is not None:
        out[prefix] = value
