"""Idempotency keys ``{submission_id}:{stage}:{item}``.

Every write or vendor activity takes one, so retries and re-runs never double-order or
double-bill. ``_`` stands for "the whole stage" when a stage has no fan-out item.
"""

from typing import Final

SEPARATOR: Final = ":"
WHOLE_STAGE: Final = "_"


def idempotency_key(submission_id: str, stage: str, item: str = WHOLE_STAGE) -> str:
    parts = (submission_id, stage, item)
    for p in parts:
        if not p or SEPARATOR in p:
            raise ValueError(f"idempotency key parts must be non-empty and contain no ':': {p!r}")
    return SEPARATOR.join(parts)


def parse_idempotency_key(key: str) -> tuple[str, str, str]:
    submission_id, stage, item = key.split(SEPARATOR)
    return submission_id, stage, item
