"""Field maps: ACORD field names ↔ ``SubmissionExtract`` paths, one map per form edition.

A map (``config/acord/{slug}.yaml``) has:

- ``entries``: scalar fields. ``path`` is a dotted path into the extract's JSON form
  (``insured.mailing_address.city``). ``value`` is a constant and ``context`` names a value
  supplied by the caller (completion date, carrier name): both are fill-only.
  ``label`` packs several values into one free-text field as ``Label: value; …``, the way
  brokers write USDOT numbers and radius into an ACORD remarks box.
- ``groups``: repeating rows (vehicles on ACORD 129, drivers on 127/163). Field names hold
  a ``{row}`` placeholder (``Vehicle_VINIdentifier_{row}``). The ``key`` field holds the
  1-based item number (the ACORD "producer identifier"), so any page reads back on its own.

Values cross the map in JSON mode (``model_dump(mode="json")``): dates are ISO strings,
money is a decimal string, enums are their values.
"""

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetuw.documents.acroform import AcroField, FieldKind, FieldValue

ROW: Final = "{row}"
_SEGMENT_SEP: Final = "; "
_LABEL_SEP: Final = ": "
_LIST_SEP: Final = ", "
_INDEX: Final = re.compile(r"^(?P<name>[^\[\]]+)(?:\[(?P<idx>\d+)\])?$")


class ValueFormat(StrEnum):
    TEXT = "text"
    DATE = "date"  # MM/DD/YYYY on the form
    INT = "int"
    MONEY = "money"  # 125,000.00 on the form
    YES_NO = "yes_no"  # Y / N
    CSV = "csv"  # list of strings, comma separated
    INT_CSV = "int_csv"  # list of ints, comma separated
    DRIVER_ID = "driver_id"  # D07 ↔ 7
    CHECKBOX = "checkbox"  # bool ↔ checked


class MapError(ValueError):
    pass


def driver_number(raw: object) -> int:
    """7, "7", " 7 " and "D07" (the extract's driver id) are all driver 7."""
    return int(str(raw).strip().lstrip("Dd"))


def encode(fmt: ValueFormat, value: Any) -> FieldValue | None:
    """JSON-mode value → form value; ``None`` leaves the field empty."""
    if value is None:
        return None
    match fmt:
        case ValueFormat.TEXT:
            return str(value)
        case ValueFormat.DATE:
            return date.fromisoformat(str(value)).strftime("%m/%d/%Y")
        case ValueFormat.INT:
            return str(int(value))
        case ValueFormat.MONEY:
            return f"{Decimal(str(value)):,.2f}"
        case ValueFormat.YES_NO:
            return "Y" if value else "N"
        case ValueFormat.CSV | ValueFormat.INT_CSV:
            items = [str(v) for v in value]
            return _LIST_SEP.join(items) if items else None
        case ValueFormat.DRIVER_ID:
            return str(driver_number(value))
        case ValueFormat.CHECKBOX:
            return bool(value)


def decode(fmt: ValueFormat, raw: FieldValue) -> Any:
    """Form value → JSON-mode value. Raises ``MapError`` on unparseable input."""
    try:
        match fmt:
            case ValueFormat.CHECKBOX:
                return bool(raw)
            case _ if isinstance(raw, bool):
                raise MapError(f"expected text for {fmt}, got a checkbox")
            case ValueFormat.TEXT:
                return raw
            case ValueFormat.DATE:
                month, day, year = (int(p) for p in raw.split("/"))
                return date(year, month, day).isoformat()
            case ValueFormat.INT:
                return int(raw.replace(",", ""))
            case ValueFormat.MONEY:
                return str(Decimal(raw.replace(",", "").replace("$", "")).quantize(Decimal("0.01")))
            case ValueFormat.YES_NO:
                if raw.upper() not in ("Y", "N"):
                    raise MapError(f"expected Y or N, got {raw!r}")
                return raw.upper() == "Y"
            case ValueFormat.CSV:
                return [p.strip() for p in raw.split(",") if p.strip()]
            case ValueFormat.INT_CSV:
                return [int(p) for p in raw.split(",") if p.strip()]
            case ValueFormat.DRIVER_ID:
                return f"D{driver_number(raw):02d}"
    except (ValueError, InvalidOperation) as e:
        raise MapError(f"cannot read {raw!r} as {fmt}: {e}") from e
    raise MapError(f"unsupported format {fmt}")  # pragma: no cover


# ── map models ───────────────────────────────────────────────────────────────────────────
class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class MapEntry(_Model):
    field: str
    path: str | None = None
    value: FieldValue | None = None
    context: str | None = None
    label: str | None = None
    format: ValueFormat = ValueFormat.TEXT
    required: bool = False

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        sources = [s for s in (self.path, self.value, self.context) if s is not None]
        if len(sources) != 1:
            raise ValueError(f"{self.field}: set exactly one of path, value, context")
        if self.required and self.path is None:
            raise ValueError(f"{self.field}: only path entries can be required")
        return self

    def at(self, row: str) -> str:
        return self.field.replace(ROW, row)


class GroupMap(_Model):
    name: str
    path: str = Field(description="List path in the extract, e.g. 'vehicles'")
    rows: list[str] = Field(min_length=1)
    key: str = Field(description="Field holding the 1-based item number ('{row}' templated)")
    entries: list[MapEntry]

    @model_validator(mode="after")
    def _templated(self) -> Self:
        for name in [self.key, *(e.field for e in self.entries)]:
            if ROW not in name:
                raise ValueError(f"group {self.name}: field {name!r} has no {ROW} placeholder")
        return self

    def field_names(self) -> list[str]:
        return [
            n.replace(ROW, r)
            for r in self.rows
            for n in [self.key, *(e.field for e in self.entries)]
        ]


class FieldMap(_Model):
    form: str
    edition: str
    map_version: int = Field(ge=1)
    entries: list[MapEntry] = Field(default_factory=list)
    groups: list[GroupMap] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        labelled: dict[str, set[str]] = defaultdict(set)
        plain: set[str] = set()
        for e in self.entries:
            if ROW in e.field:
                raise ValueError(f"{e.field}: '{{row}}' is only allowed inside groups")
            if e.label is None:
                if e.field in plain:
                    raise ValueError(f"field {e.field} is mapped twice")
                plain.add(e.field)
            elif e.label in labelled[e.field]:
                raise ValueError(f"label {e.label!r} repeats in {e.field}")
            else:
                labelled[e.field].add(e.label)
        if overlap := plain & set(labelled):
            raise ValueError(f"fields both labelled and plain: {sorted(overlap)}")
        return self

    @classmethod
    def from_yaml(cls, path: Path) -> "FieldMap":
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def group(self, name: str) -> GroupMap | None:
        return next((g for g in self.groups if g.name == name), None)

    def field_names(self) -> set[str]:
        names = {e.field for e in self.entries}
        for g in self.groups:
            names.update(g.field_names())
        return names

    def check_inventory(
        self, fields: Iterable[AcroField], rows_per_page: Mapping[str, int] | None = None
    ) -> list[str]:
        """Problems with this map against a form's field inventory (empty = consistent)."""
        by_name = {f.name: f for f in fields}
        problems: list[str] = []
        checks: list[tuple[str, MapEntry | None]] = [(e.field, e) for e in self.entries]
        checks += [(e.at(r), e) for g in self.groups for r in g.rows for e in g.entries]
        checks += [(g.key.replace(ROW, r), None) for g in self.groups for r in g.rows]
        for name, entry in checks:
            inv = by_name.get(name)
            if inv is None:
                problems.append(f"{name}: not in the form")
                continue
            wants_box = entry is not None and (
                entry.format is ValueFormat.CHECKBOX or isinstance(entry.value, bool)
            )
            is_box = inv.kind in (FieldKind.CHECKBOX, FieldKind.RADIO)
            if wants_box != is_box:
                problems.append(
                    f"{name}: mapped as {'checkbox' if wants_box else 'text'}, form has {inv.kind}"
                )
        for g in self.groups:
            expected = (rows_per_page or {}).get(g.name)
            if expected is not None and expected != len(g.rows):
                problems.append(f"group {g.name}: {len(g.rows)} rows, registry says {expected}")
        return problems


# ── JSON path helpers ──────────────────────────────────────────────────────────────────────
def get_path(data: Mapping[str, Any], path: str) -> Any:
    cur: Any = data
    for part in path.split("."):
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(part)
        if cur is None:
            return None
    return cur


def set_path(data: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur = data
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


def _leaf_paths(path: str, value: Any) -> list[str]:
    """Flat paths a value occupies (``SubmissionExtract.flatten`` convention)."""
    if isinstance(value, list):
        return [f"{path}[{i}]" for i in range(len(value))]
    return [path]


# ── write ────────────────────────────────────────────────────────────────────────────────
def _entry_value(
    entry: MapEntry, data: Mapping[str, Any], context: Mapping[str, Any]
) -> FieldValue | None:
    if entry.value is not None:
        return entry.value
    if entry.context is not None:
        raw = context.get(entry.context)
        return None if raw is None else encode(entry.format, raw)
    if entry.path is None:  # pragma: no cover - MapEntry guarantees one source
        raise MapError(f"{entry.field}: no path, value or context")
    return encode(entry.format, get_path(data, entry.path))


def _apply(
    out: dict[str, FieldValue],
    entries: Sequence[MapEntry],
    data: Mapping[str, Any],
    context: Mapping[str, Any],
    row: str | None = None,
) -> None:
    segments: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        name = e.at(row) if row is not None else e.field
        value = _entry_value(e, data, context)
        if value is None:
            continue
        if e.label is not None:
            if isinstance(value, bool):
                raise MapError(f"{name}: labelled values must be text")
            segments[name].append(f"{e.label}{_LABEL_SEP}{value}")
        else:
            out[name] = value
    for name, parts in segments.items():
        out[name] = _SEGMENT_SEP.join(parts)


def fields_for(
    fmap: FieldMap,
    data: Mapping[str, Any],
    *,
    items: Mapping[str, Sequence[tuple[int, Mapping[str, Any]]]] | None = None,
    context: Mapping[str, Any] | None = None,
) -> dict[str, FieldValue]:
    """Form values for one document: scalars from ``data``, rows from ``items``.

    ``items[group]`` lists ``(index, item)`` pairs in row order, with ``index`` the item's
    0-based position in the whole extract (vehicle 23 on the fifth 129 page is index 22).
    """
    ctx = context or {}
    out: dict[str, FieldValue] = {}
    _apply(out, fmap.entries, data, ctx)
    for g in fmap.groups:
        rows = list((items or {}).get(g.name, []))
        if len(rows) > len(g.rows):
            raise MapError(f"{len(rows)} {g.name} do not fit {len(g.rows)} rows")
        for row, (index, item) in zip(g.rows, rows, strict=False):
            out[g.key.replace(ROW, row)] = str(index + 1)
            _apply(out, g.entries, item, ctx, row)
    return out


# ── read ─────────────────────────────────────────────────────────────────────────────────
@dataclass
class ReadResult:
    """Values one document contributed. ``items`` is keyed by group path and item index."""

    data: dict[str, Any] = field(default_factory=dict)
    items: dict[str, dict[int, dict[str, Any]]] = field(default_factory=dict)
    provenance: dict[str, str] = field(default_factory=dict)  # flat path → field name
    errors: list[str] = field(default_factory=list)


def _segments(raw: FieldValue) -> dict[str, str]:
    if isinstance(raw, bool):
        return {}
    out: dict[str, str] = {}
    for seg in raw.split(_SEGMENT_SEP.strip()):
        label, sep, value = seg.strip().partition(_LABEL_SEP.strip())
        if sep and value.strip():
            out[label.strip()] = value.strip()
    return out


def _read_entries(
    entries: Sequence[MapEntry],
    fields: Mapping[str, FieldValue],
    target: dict[str, Any],
    flat_prefix: str,
    result: ReadResult,
    row: str | None = None,
) -> None:
    parsed: dict[str, dict[str, str]] = {}
    for e in entries:
        if e.path is None:
            continue
        name = e.at(row) if row is not None else e.field
        raw: FieldValue | None = fields.get(name)
        if raw is not None and e.label is not None:
            raw = parsed.setdefault(name, _segments(raw)).get(e.label)
        if raw is None:
            continue
        try:
            value = decode(e.format, raw)
        except MapError as err:
            result.errors.append(f"{name}: {err}")
            continue
        if value is False and e.format is ValueFormat.CHECKBOX:
            continue
        set_path(target, e.path, value)
        for leaf in _leaf_paths(f"{flat_prefix}{e.path}", value):
            result.provenance[leaf] = name


def read_values(fmap: FieldMap, fields: Mapping[str, FieldValue]) -> ReadResult:
    """Map form values back to extract paths (the inverse of ``fields_for``)."""
    result = ReadResult()
    _read_entries(fmap.entries, fields, result.data, "", result)
    for g in fmap.groups:
        slots = result.items.setdefault(g.path, {})
        for row in g.rows:
            key_field = g.key.replace(ROW, row)
            key = fields.get(key_field)
            if key is None or isinstance(key, bool):
                if any(fields.get(e.at(row)) not in (None, False) for e in g.entries):
                    result.errors.append(f"{key_field}: row {row} has values but no item number")
                continue
            try:
                index = int(key) - 1
            except ValueError:
                result.errors.append(f"{key_field}: item number {key!r}")
                continue
            if index in slots:
                result.errors.append(f"{key_field}: item number {key} repeats; row {row} skipped")
                continue
            item = slots.setdefault(index, {})
            _read_entries(g.entries, fields, item, f"{g.path}[{index}].", result, row)
    return result


# ── merge ────────────────────────────────────────────────────────────────────────────────
@dataclass
class MergeResult:
    data: dict[str, Any]
    provenance: dict[str, tuple[int, str]]  # flat path → (result index, field name)
    conflicts: list[str]
    missing_items: dict[str, list[int]]


def _merge_into(dst: dict[str, Any], src: Mapping[str, Any], where: str, out: list[str]) -> None:
    for k, v in src.items():
        here = f"{where}.{k}" if where else k
        if k not in dst:
            dst[k] = v
        elif isinstance(dst[k], dict) and isinstance(v, dict):
            _merge_into(dst[k], v, here, out)
        elif dst[k] != v:
            out.append(f"{here}: {dst[k]!r} vs {v!r}")


def merge(results: Sequence[ReadResult]) -> MergeResult:
    """Combine per-document reads; the first value wins and disagreements are reported."""
    data: dict[str, Any] = {}
    conflicts: list[str] = []
    provenance: dict[str, tuple[int, str]] = {}
    groups: dict[str, dict[int, dict[str, Any]]] = defaultdict(dict)
    for i, r in enumerate(results):
        _merge_into(data, r.data, "", conflicts)
        for gpath, slots in r.items.items():
            for index, item in slots.items():
                dst = groups[gpath].setdefault(index, {})
                _merge_into(dst, item, f"{gpath}[{index}]", conflicts)
        for flat, name in r.provenance.items():
            provenance.setdefault(flat, (i, name))
    missing: dict[str, list[int]] = {}
    for gpath, slots in groups.items():
        if not slots:
            continue
        top = max(slots)
        if gaps := [i for i in range(top + 1) if i not in slots]:
            missing[gpath] = gaps
        data[gpath] = [slots[i] for i in sorted(slots)]
    return MergeResult(data=data, provenance=provenance, conflicts=conflicts, missing_items=missing)


def parse_flat_path(path: str) -> list[tuple[str, int | None]]:
    """``vehicles[3].vin`` → ``[("vehicles", 3), ("vin", None)]``."""
    out: list[tuple[str, int | None]] = []
    for part in path.split("."):
        m = _INDEX.match(part)
        if not m:
            raise MapError(f"bad path segment {part!r} in {path!r}")
        idx = m.group("idx")
        out.append((m.group("name"), None if idx is None else int(idx)))
    return out
