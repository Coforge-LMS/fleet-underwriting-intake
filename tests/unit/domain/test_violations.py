"""ACD code → our rating severity, and MVR summaries over a look-back window."""

from datetime import date

import pytest

from fleetuw.domain.violations import (
    AcdCatalog,
    AcdEntry,
    AcdSeverity,
    MvrEvent,
    MvrEventType,
    summarise_mvr,
)
from tests.support.paths import CONFIG
from tests.support.personas import AS_OF


@pytest.fixture(scope="module")
def catalog() -> AcdCatalog:
    return AcdCatalog.from_yaml(CONFIG / "ref" / "acd_codes.yaml")


def test_repository_catalog_loads_and_is_non_trivial(catalog: AcdCatalog) -> None:
    assert len(catalog) >= 5
    assert {AcdSeverity.MAJOR, AcdSeverity.MINOR} <= {e.severity for e in catalog}


@pytest.mark.parametrize("code", ["A20", "A21", "A22"])
def test_alcohol_and_drug_codes_are_major(catalog: AcdCatalog, code: str) -> None:
    assert catalog.classify(code).severity is AcdSeverity.MAJOR


def test_any_a_series_code_is_major_even_if_not_listed(catalog: AcdCatalog) -> None:
    entry = catalog.classify("A98")
    assert entry.severity is AcdSeverity.MAJOR
    assert entry.inferred


def test_speeding_is_minor(catalog: AcdCatalog) -> None:
    assert catalog.classify("S92").severity is AcdSeverity.MINOR


def test_registration_is_non_moving(catalog: AcdCatalog) -> None:
    assert catalog.classify("B76").severity is AcdSeverity.NON_MOVING


def test_unknown_code_is_unknown_not_silently_minor(catalog: AcdCatalog) -> None:
    entry = catalog.classify("Z99")
    assert entry.severity is AcdSeverity.UNKNOWN
    assert entry.inferred


def test_codes_are_normalised(catalog: AcdCatalog) -> None:
    assert catalog.classify(" s92 ").code == "S92"


def test_severity_points_follow_the_entry() -> None:
    cat = AcdCatalog([AcdEntry(code="S92", description="x", severity="MINOR", points=2)])
    assert cat.classify("S92").points == 2


def test_duplicate_codes_are_rejected() -> None:
    e = AcdEntry(code="S92", description="x", severity="MINOR", points=2)
    with pytest.raises(ValueError, match="duplicate"):
        AcdCatalog([e, e])


@pytest.mark.parametrize("code", ["", "S9", "S9222", "92S", "S-92"])
def test_malformed_codes_are_rejected(code: str) -> None:
    with pytest.raises(ValueError, match="code"):
        AcdEntry(code=code, description="x", severity="MINOR", points=0)


def _event(code: str, on: date, kind: MvrEventType = MvrEventType.VIOLATION) -> MvrEvent:
    return MvrEvent(type=kind, acd_code=code, event_date=on, conviction_date=on, state="OH")


def test_summarise_counts_within_lookback(catalog: AcdCatalog) -> None:
    events = [
        _event("A21", date(2025, 3, 1)),  # major, in window
        _event("S92", date(2024, 6, 1)),  # minor, in window
        _event("S92", date(2023, 12, 2)),  # minor, in window (3y back is 2023-12-01)
        _event("S92", date(2023, 11, 30)),  # minor, out of window
        _event("B76", date(2026, 1, 1)),  # non-moving
        _event("W99", date(2025, 1, 1), MvrEventType.ACCIDENT),
    ]
    s = summarise_mvr(events, catalog, as_of=AS_OF, lookback_years=3)
    assert s.major_count == 1
    assert s.minor_count == 2
    assert s.non_moving_count == 1
    assert s.accident_count == 1
    assert s.unknown_codes == []
    assert s.points == catalog.classify("A21").points + 2 * catalog.classify("S92").points
    assert s.has_alcohol_drug_major
    assert s.major_codes == ["A21"]


def test_summarise_reports_unknown_codes(catalog: AcdCatalog) -> None:
    s = summarise_mvr([_event("Z99", date(2026, 1, 1))], catalog, as_of=AS_OF)
    assert s.unknown_codes == ["Z99"]


def test_summarise_of_clean_record(catalog: AcdCatalog) -> None:
    s = summarise_mvr([], catalog, as_of=AS_OF)
    assert (s.major_count, s.minor_count, s.points) == (0, 0, 0)
    assert not s.has_alcohol_drug_major


def test_suspension_events_are_counted(catalog: AcdCatalog) -> None:
    ev = MvrEvent(type=MvrEventType.SUSPENSION, event_date=date(2026, 2, 1), state="OH")
    s = summarise_mvr([ev], catalog, as_of=AS_OF)
    assert s.suspension_count == 1
