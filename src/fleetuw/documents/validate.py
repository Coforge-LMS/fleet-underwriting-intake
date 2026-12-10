"""Intake data-quality checks. Any DQ flag forces REFER downstream (ZEN decision table)."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Final

from fleetuw.documents.fieldmap import FieldMap, get_path
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import SubmissionExtract

#: Key fields whose provenance confidence must reach the threshold.
KEY_FIELDS: Final = ("vin", "date_of_birth", "license.number")
LOW_CONFIDENCE: Final = 0.7


@dataclass(frozen=True)
class DqReport:
    flags: list[DqFlag]
    details: dict[DqFlag, list[str]] = field(default_factory=dict)


def missing_required(extract: SubmissionExtract, maps: Iterable[FieldMap]) -> list[str]:
    """Required map paths without a value: scalars once, group entries per extracted row."""
    data = extract.model_dump(mode="json", exclude={"provenance"})
    out: list[str] = []
    seen: set[str] = set()
    for fmap in maps:
        for e in fmap.entries:
            if e.required and e.path and e.path not in seen:
                seen.add(e.path)
                if get_path(data, e.path) in (None, "", []):
                    out.append(e.path)
        for g in fmap.groups:
            for i, item in enumerate(data.get(g.path) or []):
                for e in g.entries:
                    path = f"{g.path}[{i}].{e.path}"
                    if e.required and e.path and path not in seen:
                        seen.add(path)
                        if get_path(item, e.path) in (None, ""):
                            out.append(path)
    return out


def dq_checks(
    extract: SubmissionExtract | None,
    maps: Sequence[FieldMap],
    *,
    unknown_documents: Sequence[str] = (),
    failed_documents: Sequence[str] = (),
    dropped_rows: Sequence[str] = (),
    threshold: float = LOW_CONFIDENCE,
) -> DqReport:
    details: dict[DqFlag, list[str]] = {}

    def flag(f: DqFlag, items: Iterable[str]) -> None:
        if found := list(items):
            details.setdefault(f, []).extend(found)

    flag(DqFlag.DQ_UNKNOWN_FORM_EDITION, unknown_documents)
    flag(DqFlag.DQ_LOW_CONFIDENCE, failed_documents)
    if extract is None:
        flag(DqFlag.DQ_MISSING_REQUIRED_FIELD, ["no valid extract"])
    else:
        n, declared = len(extract.vehicles), extract.declared_vehicle_count
        if declared is not None and declared != n:
            flag(DqFlag.DQ_VEHICLE_COUNT_MISMATCH, [f"{n} vehicles scheduled, {declared} declared"])
        n, declared = len(extract.drivers), extract.declared_driver_count
        if declared is not None and declared != n:
            flag(DqFlag.DQ_DRIVER_COUNT_MISMATCH, [f"{n} drivers scheduled, {declared} declared"])
        # A low-confidence VIN is an unconfirmed LLM read: DQ_LOW_CONFIDENCE (below) sends it
        # to a person; calling it invalid would blame the broker for what may be a misread.
        low = {k for k, p in extract.provenance.items() if p.confidence < threshold}
        flag(
            DqFlag.DQ_INVALID_VIN,
            (
                f"{v.vin}: {', '.join(v.vin_issues)}"
                for i, v in enumerate(extract.vehicles)
                if v.vin_issues and f"vehicles[{i}].vin" not in low
            ),
        )
        flag(DqFlag.DQ_MISSING_REQUIRED_FIELD, [*missing_required(extract, maps), *dropped_rows])
        flag(
            DqFlag.DQ_LOW_CONFIDENCE,
            (
                f"{path} ({p.confidence:.2f})"
                for path, p in extract.provenance.items()
                if p.confidence < threshold and path.endswith(KEY_FIELDS)
            ),
        )
    return DqReport(flags=[f for f in DqFlag if f in details], details=details)
