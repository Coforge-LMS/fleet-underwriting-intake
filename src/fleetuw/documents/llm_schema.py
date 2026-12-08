"""Structured-output models for LLM extraction, derived from the ACORD field maps.

The LLM reads values *as printed on the form* (dates ``MM/DD/YYYY``, money ``125,000.00``,
``Y``/``N``); ``to_acro_fields`` turns its answer back into AcroForm field values, and the
same ``read_values`` that reads fillable PDFs normalises them. One map, one normaliser, for
every extraction path.

Schema rules (structured outputs): every property is required, text is ``""`` when blank,
checkboxes are booleans, repeating groups are arrays of row objects. No unions, no nulls.
Fill-only entries (``value``/``context``) are not read and are left out.
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field, create_model

from fleetuw.documents.acroform import FieldValue
from fleetuw.documents.fieldmap import (
    _LABEL_SEP,
    _SEGMENT_SEP,
    ROW,
    FieldMap,
    GroupMap,
    MapEntry,
    ValueFormat,
    _segments,
)

ITEM_NUMBER: Final = "item_number"

_HINTS: Final[dict[ValueFormat, str]] = {
    ValueFormat.TEXT: "text as printed",
    ValueFormat.DATE: "date as printed, MM/DD/YYYY",
    ValueFormat.INT: "whole number as printed, digits only",
    ValueFormat.MONEY: "amount as printed, e.g. 125,000.00",
    ValueFormat.YES_NO: "Y or N",
    ValueFormat.CSV: "comma-separated list as printed",
    ValueFormat.INT_CSV: "comma-separated whole numbers",
    ValueFormat.DRIVER_ID: "driver number as printed, digits only",
    ValueFormat.CHECKBOX: "true if the box is checked",
}


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


@dataclass(frozen=True)
class _Prop:
    name: str
    field: str  # AcroForm field name ('{row}' templated inside groups)
    label: str | None
    format: ValueFormat


def _props(entries: list[MapEntry]) -> list[_Prop]:
    out: list[_Prop] = []
    taken: set[str] = set()
    for e in entries:
        if e.path is None:
            continue
        name = e.path.replace(".", "__")
        if name in taken:
            name = f"{name}__{e.field.replace(ROW, '').strip('_')}"
        taken.add(name)
        out.append(_Prop(name, e.field, e.label, e.format))
    return out


def _describe(p: _Prop, path: str | None) -> str:
    field = p.field.replace(f"_{ROW}", "").replace(ROW, "")
    where = f"form field {field}" + (f", segment '{p.label}'" if p.label else "")
    target = f"; extract path {path}" if path else ""
    blank = "" if p.format is ValueFormat.CHECKBOX else "; empty string if blank"
    return f"{_HINTS[p.format]} ({where}{target}){blank}"


def _fields_for(props: list[_Prop], entries: list[MapEntry]) -> dict[str, Any]:
    paths = {(e.field, e.label): e.path for e in entries}
    return {
        p.name: (
            bool if p.format is ValueFormat.CHECKBOX else str,
            Field(description=_describe(p, paths.get((p.field, p.label)))),
        )
        for p in props
    }


def _row_props(g: GroupMap) -> list[_Prop]:
    props = _props(g.entries)
    if all(p.field != g.key for p in props):
        props.insert(0, _Prop(ITEM_NUMBER, g.key, None, ValueFormat.INT))
    return props


def _row_model(fmap: FieldMap, g: GroupMap) -> type[BaseModel]:
    props = _row_props(g)
    fields = _fields_for(props, g.entries)
    if props[0].name == ITEM_NUMBER:
        fields[ITEM_NUMBER] = (
            str,
            Field(description=f"the row's item number as printed (form field {g.key})"),
        )
    name = f"Acord{fmap.form}_{g.name.title()}Row"
    return create_model(name, __base__=_Answer, **fields)


_MODELS: dict[tuple[str, str, int], type[BaseModel]] = {}


def output_model_for(fmap: FieldMap) -> type[BaseModel]:
    """The answer model for one form edition (memoised per map version): scalars plus one
    array per repeating group."""
    key = (fmap.form, fmap.edition, fmap.map_version)
    if key not in _MODELS:
        _MODELS[key] = _build(fmap)
    return _MODELS[key]


def _build(fmap: FieldMap) -> type[BaseModel]:
    fields = _fields_for(_props(fmap.entries), fmap.entries)
    for g in fmap.groups:
        fields[g.name] = (
            list[_row_model(fmap, g)],  # type: ignore[misc]
            Field(
                description=f"one object per filled row of the {g.name} table "
                f"(at most {len(g.rows)}), in printed order; omit empty rows"
            ),
        )
    return create_model(f"Acord{fmap.form}Answer", __base__=_Answer, **fields)


# ── answer → AcroForm fields ──────────────────────────────────────────────────────────────
def _put(
    out: dict[str, FieldValue],
    segments: dict[str, list[str]],
    p: _Prop,
    value: Any,
    row: str | None,
) -> None:
    name = p.field.replace(ROW, row) if row is not None else p.field
    if isinstance(value, bool):
        if value:
            out[name] = True
        return
    text = str(value).strip()
    if not text:
        return
    if p.label is not None:
        segments[name].append(f"{p.label}{_LABEL_SEP}{text}")
    else:
        out[name] = text


def to_acro_fields(fmap: FieldMap, answer: BaseModel) -> tuple[dict[str, FieldValue], list[str]]:
    """AcroForm values equivalent to the answer, plus problems (rows that do not fit)."""
    data = answer.model_dump()
    out: dict[str, FieldValue] = {}
    segments: dict[str, list[str]] = defaultdict(list)
    errors: list[str] = []
    for p in _props(fmap.entries):
        _put(out, segments, p, data.get(p.name), None)
    for g in fmap.groups:
        props = _row_props(g)
        rows = [r for r in data.get(g.name, []) if any(v not in ("", False) for v in r.values())]
        if len(rows) > len(g.rows):
            errors.append(
                f"{g.name}: {len(rows)} rows read, the form has {len(g.rows)}; extra rows dropped"
            )
        for letter, item in zip(g.rows, rows, strict=False):
            for p in props:
                _put(out, segments, p, item.get(p.name), letter)
    for name, parts in segments.items():
        out[name] = _SEGMENT_SEP.join(parts)
    return out, errors


def from_acro_fields(fmap: FieldMap, fields: Mapping[str, FieldValue]) -> BaseModel:
    """The answer a perfect reader would give for these field values (tests, fakes)."""
    model = output_model_for(fmap)
    parsed: dict[str, dict[str, str]] = {}

    def value(p: _Prop, row: str | None) -> Any:
        name = p.field.replace(ROW, row) if row is not None else p.field
        raw = fields.get(name)
        if p.format is ValueFormat.CHECKBOX:
            return raw is True
        if raw is not None and p.label is not None:
            raw = parsed.setdefault(name, _segments(raw)).get(p.label)
        return "" if raw is None or isinstance(raw, bool) else raw

    data: dict[str, Any] = {p.name: value(p, None) for p in _props(fmap.entries)}
    for g in fmap.groups:
        props = _row_props(g)
        data[g.name] = [
            {p.name: value(p, r) for p in props}
            for r in g.rows
            if fields.get(g.key.replace(ROW, r)) is not None
        ]
    return model.model_validate(data)
