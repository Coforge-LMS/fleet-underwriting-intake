"""ACD codes, our rating severity per code, and MVR summaries.

ACD (AAMVA Code Dictionary) codes are a letter and two digits (``A21``, ``S92``). Severity
(MAJOR / MINOR / NON_MOVING) is *our* rating classification, kept as reference data in
``config/ref/acd_codes.yaml`` and loaded into ``ref.acd_codes``. Two rules apply to codes
that are not listed: the A-series (alcohol and drugs) is always MAJOR, and anything else is
UNKNOWN so the rules can refer it rather than treat it as clean.
"""

from collections.abc import Iterable, Iterator
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

import yaml
from pydantic import BeforeValidator, Field, StringConstraints

from fleetuw.domain.common import DomainModel, UsState

ALCOHOL_DRUG_PREFIX: Final = "A"


def _normalise_code(v: object) -> object:
    return v.strip().upper() if isinstance(v, str) else v


AcdCode = Annotated[
    str, BeforeValidator(_normalise_code), StringConstraints(pattern=r"^[A-Z][0-9]{2}$")
]
"""A letter and two digits, e.g. ``A21``; input is trimmed and upper-cased."""


class AcdSeverity(StrEnum):
    MAJOR = "MAJOR"
    MINOR = "MINOR"
    NON_MOVING = "NON_MOVING"
    UNKNOWN = "UNKNOWN"


class AcdEntry(DomainModel):
    code: AcdCode
    description: str
    severity: AcdSeverity
    points: int = Field(ge=0, le=20)
    inferred: bool = Field(default=False, description="Not in the catalog: classified by rule")

    @property
    def is_alcohol_drug(self) -> bool:
        return self.code.startswith(ALCOHOL_DRUG_PREFIX)


# Points for codes classified by rule rather than listed.
_INFERRED_POINTS: Final = {AcdSeverity.MAJOR: 6, AcdSeverity.UNKNOWN: 0}


class AcdCatalog:
    """Lookup of ACD code → severity and points."""

    def __init__(self, entries: Iterable[AcdEntry]) -> None:
        self._entries: dict[str, AcdEntry] = {}
        for e in entries:
            if e.code in self._entries:
                raise ValueError(f"duplicate ACD code {e.code}")
            self._entries[e.code] = e

    @classmethod
    def from_yaml(cls, path: Path) -> "AcdCatalog":
        data = yaml.safe_load(path.read_text())
        return cls(AcdEntry.model_validate(row) for row in data["codes"])

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self) -> Iterator[AcdEntry]:
        return iter(self._entries.values())

    def classify(self, code: str) -> AcdEntry:
        norm = code.strip().upper()
        if norm in self._entries:
            return self._entries[norm]
        severity = (
            AcdSeverity.MAJOR if norm.startswith(ALCOHOL_DRUG_PREFIX) else AcdSeverity.UNKNOWN
        )
        return AcdEntry(
            code=norm,
            description=f"Unlisted ACD code ({severity.value.lower()} by rule)",
            severity=severity,
            points=_INFERRED_POINTS[severity],
            inferred=True,
        )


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


class MvrSummary(DomainModel):
    lookback_years: int
    major_count: int = 0
    minor_count: int = 0
    non_moving_count: int = 0
    accident_count: int = 0
    suspension_count: int = 0
    points: int = 0
    major_codes: list[str] = Field(default_factory=list)
    unknown_codes: list[str] = Field(default_factory=list)
    has_alcohol_drug_major: bool = False


def _years_before(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:  # 29 Feb in a non-leap target year
        return d.replace(year=d.year - years, day=28)


def summarise_mvr(
    events: Iterable[MvrEvent], catalog: AcdCatalog, *, as_of: date, lookback_years: int = 3
) -> MvrSummary:
    """Count events whose date falls within ``lookback_years`` before ``as_of`` (inclusive)."""
    since = _years_before(as_of, lookback_years)
    major = minor = non_moving = accidents = suspensions = points = 0
    major_codes: list[str] = []
    unknown: list[str] = []
    alcohol = False
    for ev in events:
        if not since <= ev.event_date <= as_of:
            continue
        if ev.type is MvrEventType.ACCIDENT:
            accidents += 1
            continue
        if ev.type is MvrEventType.SUSPENSION:
            suspensions += 1
            continue
        if ev.acd_code is None:
            continue
        entry = catalog.classify(ev.acd_code)
        points += entry.points
        match entry.severity:
            case AcdSeverity.MAJOR:
                major += 1
                major_codes.append(entry.code)
                alcohol = alcohol or entry.is_alcohol_drug
            case AcdSeverity.MINOR:
                minor += 1
            case AcdSeverity.NON_MOVING:
                non_moving += 1
            case AcdSeverity.UNKNOWN:
                unknown.append(entry.code)
    return MvrSummary(
        lookback_years=lookback_years,
        major_count=major,
        minor_count=minor,
        non_moving_count=non_moving,
        accident_count=accidents,
        suspension_count=suspensions,
        points=points,
        major_codes=sorted(major_codes),
        unknown_codes=sorted(unknown),
        has_alcohol_drug_major=alcohol,
    )
