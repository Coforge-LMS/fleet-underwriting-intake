"""MVR events and their ACD codes.

ACD (AAMVA Code Dictionary) codes are a letter and two digits (``A21``, ``S92``).
"""

from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import BeforeValidator, StringConstraints

from fleetuw.domain.common import DomainModel, UsState


def _normalise_code(v: object) -> object:
    return v.strip().upper() if isinstance(v, str) else v


AcdCode = Annotated[
    str, BeforeValidator(_normalise_code), StringConstraints(pattern=r"^[A-Z][0-9]{2}$")
]
"""A letter and two digits, e.g. ``A21``; input is trimmed and upper-cased."""


class MvrEventType(StrEnum):
    VIOLATION = "VIOLATION"
    ACCIDENT = "ACCIDENT"
    SUSPENSION = "SUSPENSION"


class MvrEvent(DomainModel):
    """One event from an MVR ``EventList`` (normalised from the vendor shape)."""

    type: MvrEventType
    event_date: date
    acd_code: AcdCode | None = None
    conviction_date: date | None = None
    state: UsState | None = None
    description: str | None = None
    is_commercial: bool | None = None
