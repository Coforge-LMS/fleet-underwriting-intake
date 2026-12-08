"""Flat per-document values ↔ ``ReadResult``, and the completeness score that drives the
text → vision cascade. Pure functions; the extractors and the assembler share them."""

from collections.abc import Mapping
from typing import Any

from fleetuw.documents.fieldmap import FieldMap, ReadResult, parse_flat_path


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


def completeness(fmap: FieldMap, read: ReadResult) -> float:
    """Share of the map's required values present: scalars once, group entries per row read."""
    want = got = 0
    flat = flat_values(read)
    for e in fmap.entries:
        if e.required and e.path is not None:
            want += 1
            got += any(k == e.path or k.startswith(f"{e.path}[") for k in flat)
    for g in fmap.groups:
        required = [e.path for e in g.entries if e.required and e.path is not None]
        for item in read.items.get(g.path, {}).values():
            item_flat: dict[str, Any] = {}
            _flatten(item_flat, "", item)
            want += len(required)
            got += sum(1 for p in required if p in item_flat)
    return 1.0 if want == 0 else got / want
