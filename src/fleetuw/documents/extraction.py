"""Flat per-document values ↔ ``ReadResult``, and the VIN check on LLM reads. Pure
functions; the extractors and the assembler share them."""

import re
from collections.abc import Mapping, Sequence
from typing import Any

from fleetuw.documents.fieldmap import ReadResult, parse_flat_path
from fleetuw.domain.vin import is_valid_vin, normalise_vin


def _flatten(out: dict[str, Any], prefix: str, value: Any) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            _flatten(out, f"{prefix}.{k}" if prefix else k, v)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _flatten(out, f"{prefix}[{i}]", v)
    elif value is not None:
        out[prefix] = value


def flat_values(read: ReadResult) -> dict[str, Any]:
    """``SubmissionExtract.flatten()``-style leaves of one document's read."""
    out: dict[str, Any] = {}
    _flatten(out, "", read.data)
    for gpath, slots in read.items.items():
        for index, item in slots.items():
            _flatten(out, f"{gpath}[{index}]", item)
    return out


def _listify(node: Any) -> Any:
    if isinstance(node, dict):
        if node and all(isinstance(k, int) for k in node):
            return [_listify(node[k]) for k in sorted(node)]
        return {k: _listify(v) for k, v in node.items()}
    return node


def to_read_result(
    values: Mapping[str, Any], provenance: Mapping[str, str], groups: set[str]
) -> ReadResult:
    """Inverse of ``flat_values``: top-level indexed paths in ``groups`` become items."""
    result = ReadResult(provenance=dict(provenance))
    tree: dict[Any, Any] = {}
    for flat, value in values.items():
        cur = tree
        parts = parse_flat_path(flat)
        steps: list[Any] = []
        for name, idx in parts:
            steps.append(name)
            if idx is not None:
                steps.append(idx)
        for step in steps[:-1]:
            cur = cur.setdefault(step, {})
        cur[steps[-1]] = value
    for key, sub in tree.items():
        if key in groups and isinstance(sub, dict):
            result.items[key] = {i: _listify(item) for i, item in sub.items()}
        else:
            result.data[key] = _listify(sub)
    return result


def unverified_vins(values: Mapping[str, Any], page_text: Sequence[str]) -> list[str]:
    """Flat keys of the VINs an LLM read that the document does not confirm.

    With a text layer (a flattened PDF) the VIN must appear in it as printed; without one (a
    scan) it must be a valid VIN: 17 characters and a correct check digit. A model misreading
    a scanned VIN looks exactly like a broker's typo, so neither is trusted unchecked.
    """
    text = "\n".join(page_text).upper()
    has_text = bool(text.strip())

    def printed(vin: str) -> bool:  # a whole token: a truncated read is not "printed"
        return re.search(rf"(?<![A-Z0-9]){re.escape(vin)}(?![A-Z0-9])", text) is not None

    return [
        key
        for key, value in values.items()
        if key.endswith(".vin")
        and isinstance(value, str)
        and (vin := normalise_vin(value))
        and not (printed(vin) if has_text else is_valid_vin(vin))
    ]
