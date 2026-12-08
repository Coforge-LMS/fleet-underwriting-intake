"""Compare a payload's shape (keys and JSON types, recursively) with a contract example."""

import json
from pathlib import Path
from typing import Any

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


def contract(rel: str) -> Any:
    return json.loads((CONTRACTS / rel).read_text())


def _kind(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "number"
    return type(v).__name__


def shape_problems(
    example: Any, actual: Any, where: str = "$", *, nullable: frozenset[str] = frozenset()
) -> list[str]:
    """Keys of ``example`` missing from ``actual``, and type mismatches.

    ``null`` is accepted at ``nullable`` paths and wherever the example itself is ``null``.
    """
    if isinstance(example, dict):
        if not isinstance(actual, dict):
            return [f"{where}: expected object, got {_kind(actual)}"]
        out: list[str] = []
        for k, v in example.items():
            if k not in actual:
                out.append(f"{where}.{k}: missing")
            else:
                out += shape_problems(v, actual[k], f"{where}.{k}", nullable=nullable)
        return out
    if isinstance(example, list):
        if not isinstance(actual, list):
            return [f"{where}: expected array, got {_kind(actual)}"]
        if example and actual:
            return [
                p
                for item in actual
                for p in shape_problems(example[0], item, f"{where}[]", nullable=nullable)
            ]
        return []
    if actual is None and (where in nullable or example is None):
        return []
    if example is None:
        return []
    return (
        []
        if _kind(example) == _kind(actual)
        else [f"{where}: expected {_kind(example)}, got {_kind(actual)}"]
    )
