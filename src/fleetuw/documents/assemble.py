"""Per-document extractions (+ the xlsx driver schedule) → one ``SubmissionExtract``.

ACORD documents win over the spreadsheet and the first document wins among ACORDs;
disagreements are reported as conflicts. Values the domain model rejects (an LLM reading
"Ohio" where a state code belongs) are dropped one by one and reported, so one bad value
never costs the whole extract. An object missing a required field is dropped whole (a
mailing address without a state, a licence without a number), and so is a vehicle or
driver missing its identifier.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import ValidationError

from fleetuw.documents.extraction import to_read_result
from fleetuw.documents.fieldmap import ReadResult, merge
from fleetuw.domain.extract import DocumentRef, ExtractionPath, FieldProvenance, SubmissionExtract
from fleetuw.ports.documents import DocumentExtraction

GROUPS: Final = frozenset({"vehicles", "drivers"})
_MAX_REPAIRS: Final = 200
_INDEXED = re.compile(r"^(?P<group>[a-z_]+)\[(?P<idx>\d+)\](?P<rest>.*)$")


@dataclass(frozen=True)
class SourceDocument:
    """One extracted document and where it came from."""

    filename: str
    object_key: str | None
    extraction: DocumentExtraction


@dataclass
class Assembly:
    extract: SubmissionExtract | None
    conflicts: list[str] = field(default_factory=list)
    missing_items: dict[str, list[int]] = field(default_factory=dict)
    dropped_rows: list[str] = field(default_factory=list)  # rows without an identifier
    rejected: list[str] = field(default_factory=list)  # values the domain model rejected
    errors: list[str] = field(default_factory=list)


def _remap(flat: str, index_maps: dict[str, dict[int, int]]) -> str | None:
    m = _INDEXED.match(flat)
    if not m or m.group("group") not in index_maps:
        return flat
    new = index_maps[m.group("group")].get(int(m.group("idx")))
    return None if new is None else f"{m.group('group')}[{new}]{m.group('rest')}"


def _delete(data: dict[str, Any], loc: Sequence[str | int]) -> bool:
    cur: Any = data
    for step in loc[:-1]:
        try:
            cur = cur[step]
        except (KeyError, IndexError, TypeError):
            return False
    try:
        del cur[loc[-1]]
    except (KeyError, IndexError, TypeError):
        return False
    return True


def assemble(
    documents: Sequence[SourceDocument],
    *,
    schedule: ReadResult | None = None,
    schedule_key: str | None = None,
) -> Assembly:
    reads = [
        to_read_result(
            d.extraction.values,
            {k: p.source_field or "" for k, p in d.extraction.provenance.items()},
            set(GROUPS),
        )
        for d in documents
    ]
    if schedule is not None:
        reads.append(schedule)
    merged = merge(reads)
    out = Assembly(extract=None, conflicts=merged.conflicts, missing_items=merged.missing_items)
    index_maps = {
        g: {
            old: new
            for new, old in enumerate(sorted({i for r in reads for i in r.items.get(g, {})}))
        }
        for g in GROUPS
    }

    provenance: dict[str, FieldProvenance] = {}
    for flat, (i, source) in merged.provenance.items():
        key = _remap(flat, index_maps)
        if key is None:
            continue
        if i < len(documents):
            doc = documents[i]
            prov = doc.extraction.provenance[flat]
            provenance[key] = prov.model_copy(
                update={
                    "document": prov.document.model_copy(
                        update={"object_key": doc.object_key or doc.filename}
                    )
                }
            )
        else:
            provenance[key] = FieldProvenance(
                document=DocumentRef(form="xlsx", object_key=schedule_key),
                path=ExtractionPath.XLSX,
                source_field=source,
                confidence=1.0,
            )

    data = merged.data
    for _ in range(_MAX_REPAIRS):
        try:
            extract = SubmissionExtract.model_validate(data)
        except ValidationError as e:
            fixed = _repair(data, e, out)
            if fixed is None:
                out.errors.append(f"invalid extract: {e.errors(include_url=False)[0]['msg']}")
                return out
            if isinstance(fixed, tuple):
                provenance = _drop_row(provenance, *fixed)
            continue
        known = extract.flatten().keys()
        kept = {k: v for k, v in provenance.items() if k in known}
        out.extract = extract.model_copy(update={"provenance": kept})
        # model_copy skips validation; re-validate once so provenance paths are checked.
        out.extract = SubmissionExtract.model_validate(out.extract.model_dump())
        return out
    out.errors.append("invalid extract: too many rejected values")  # pragma: no cover
    return out


def _drop_row(
    provenance: dict[str, FieldProvenance], group: str, index: int
) -> dict[str, FieldProvenance]:
    """Provenance after ``group[index]`` is removed: its keys go, later rows shift down."""
    out: dict[str, FieldProvenance] = {}
    for key, prov in provenance.items():
        m = _INDEXED.match(key)
        if not m or m.group("group") != group:
            out[key] = prov
            continue
        i = int(m.group("idx"))
        if i != index:
            out[f"{group}[{i - 1 if i > index else i}]{m.group('rest')}"] = prov
    return out


def _repair(
    data: dict[str, Any], err: ValidationError, out: Assembly
) -> tuple[str, int] | bool | None:
    """Drop the first rejected value, or the object missing a required field: the whole row
    when it is the row's own identifier (``vehicles[0].vin``), else the nearest parent
    (``insured.mailing_address``, ``drivers[0].license``).

    Returns ``(group, index)`` for a dropped row, ``True`` for a dropped value or object,
    ``None`` when the error cannot be repaired (e.g. no insured name at all).
    """
    first = err.errors(include_url=False)[0]
    loc = list(first["loc"])
    if first["type"] == "missing":
        parent = loc[:-1]
        if len(parent) == 2 and parent[0] in GROUPS and isinstance(parent[1], int):
            if not _delete(data, parent):
                return None
            out.dropped_rows.append(f"{parent[0]}[{parent[1]}]: row dropped, no {loc[-1]}")
            return str(parent[0]), int(parent[1])
        if parent and _delete(data, parent):
            out.rejected.append(f"{'.'.join(map(str, parent))}: dropped, no {loc[-1]}")
            return True
        return None
    if _delete(data, loc):
        out.rejected.append(f"{'.'.join(map(str, loc))}: {first['msg']}")
        return True
    return None
