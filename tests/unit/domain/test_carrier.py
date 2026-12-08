"""CSA BASICs: intervention thresholds, alerts and carrier summaries."""

from datetime import date

import pytest

from fleetuw.domain.carrier import (
    AuthorityStatus,
    BasicCategory,
    BasicScore,
    CarrierProfile,
    CarrierSafety,
    SafetyRating,
    intervention_threshold,
)


@pytest.mark.parametrize(
    ("category", "general", "hazmat", "passenger"),
    [
        (BasicCategory.UNSAFE_DRIVING, 65, 60, 50),
        (BasicCategory.HOS_COMPLIANCE, 65, 60, 50),
        (BasicCategory.CRASH_INDICATOR, 65, 60, 50),
        (BasicCategory.VEHICLE_MAINTENANCE, 80, 75, 65),
        (BasicCategory.CONTROLLED_SUBSTANCES_ALCOHOL, 80, 75, 65),
        (BasicCategory.HAZMAT_COMPLIANCE, 80, 75, 65),
        (BasicCategory.DRIVER_FITNESS, 80, 75, 65),
    ],
)
def test_fmcsa_intervention_thresholds(
    category: BasicCategory, general: int, hazmat: int, passenger: int
) -> None:
    assert intervention_threshold(category, CarrierProfile.GENERAL) == general
    assert intervention_threshold(category, CarrierProfile.HAZMAT) == hazmat
    assert intervention_threshold(category, CarrierProfile.PASSENGER) == passenger


def test_there_are_seven_basics() -> None:
    assert len(BasicCategory) == 7


def test_alert_at_or_above_threshold() -> None:
    assert BasicScore(category="HOS_COMPLIANCE", percentile=65, threshold=65).alert
    assert not BasicScore(category="HOS_COMPLIANCE", percentile=64.9, threshold=65).alert


def test_insufficient_data_is_never_an_alert() -> None:
    s = BasicScore(category="HOS_COMPLIANCE", percentile=None, threshold=65)
    assert not s.alert


@pytest.mark.parametrize("pct", [-1, 100.1])
def test_percentile_bounds(pct: float) -> None:
    with pytest.raises(ValueError, match="percentile"):
        BasicScore(category="HOS_COMPLIANCE", percentile=pct, threshold=65)


def _summit() -> CarrierSafety:
    return CarrierSafety(
        dot_number="3123456",
        legal_name="Summit Haulers Inc",
        authority_status=AuthorityStatus.ACTIVE,
        safety_rating=SafetyRating.SATISFACTORY,
        profile=CarrierProfile.GENERAL,
        basics=[
            BasicScore(category="HOS_COMPLIANCE", percentile=78, threshold=65),
            BasicScore(category="UNSAFE_DRIVING", percentile=40, threshold=65),
            BasicScore(category="VEHICLE_MAINTENANCE", percentile=None, threshold=80),
        ],
        vehicle_oos_rate=0.18,
        driver_oos_rate=0.04,
        crashes_24m=1,
        power_units=22,
        drivers=25,
        as_of=date(2026, 11, 28),
    )


def test_carrier_summary() -> None:
    c = _summit()
    assert c.max_basic_percentile == 78
    assert [b.category for b in c.basics_above_threshold] == [BasicCategory.HOS_COMPLIANCE]
    assert c.basic(BasicCategory.HOS_COMPLIANCE) is not None
    assert c.basic(BasicCategory.DRIVER_FITNESS) is None
    assert c.authority_active


def test_carrier_without_scores_has_no_max() -> None:
    c = _summit().model_copy(update={"basics": []})
    assert c.max_basic_percentile is None


def test_dot_number_is_digits() -> None:
    with pytest.raises(ValueError, match="dot_number"):
        _summit().model_validate({**_summit().model_dump(), "dot_number": "US123"})


def test_duplicate_basics_are_rejected() -> None:
    data = _summit().model_dump()
    data["basics"] = [data["basics"][0], data["basics"][0]]
    with pytest.raises(ValueError, match="duplicate BASIC"):
        CarrierSafety.model_validate(data)


def test_with_default_thresholds_fills_thresholds_from_profile() -> None:
    s = BasicScore.with_default_threshold(BasicCategory.HOS_COMPLIANCE, 70, CarrierProfile.HAZMAT)
    assert s.threshold == 60
    assert s.alert
