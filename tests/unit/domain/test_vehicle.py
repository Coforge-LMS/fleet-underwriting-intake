"""Vehicle classes from GVWR (FHWA classes 1-8) and vehicle-level helpers."""

from decimal import Decimal

import pytest

from fleetuw.domain.vehicle import (
    BodyType,
    Vehicle,
    VehicleClass,
    WeightCategory,
    vehicle_class_for_gvwr,
)


@pytest.mark.parametrize(
    ("gvwr", "cls"),
    [
        (1, 1),
        (6_000, 1),
        (6_001, 2),
        (10_000, 2),
        (10_001, 3),
        (14_000, 3),
        (14_001, 4),
        (16_000, 4),
        (16_001, 5),
        (19_500, 5),
        (19_501, 6),
        (26_000, 6),
        (26_001, 7),
        (33_000, 7),
        (33_001, 8),
        (80_000, 8),
    ],
)
def test_gvwr_class_boundaries(gvwr: int, cls: int) -> None:
    assert vehicle_class_for_gvwr(gvwr) == VehicleClass(cls)


@pytest.mark.parametrize("gvwr", [0, -5])
def test_gvwr_must_be_positive(gvwr: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        vehicle_class_for_gvwr(gvwr)


@pytest.mark.parametrize(
    ("cls", "cat"),
    [(1, "light"), (2, "light"), (3, "medium"), (6, "medium"), (7, "heavy"), (8, "heavy")],
)
def test_weight_category(cls: int, cat: str) -> None:
    assert VehicleClass(cls).weight_category is WeightCategory(cat)


def _tractor(**kw: object) -> Vehicle:
    data: dict[str, object] = {
        "vin": "1m8gdm9axkp042788",
        "model_year": 2021,
        "make": "Freightliner",
        "model": "Cascadia",
        "body_type": BodyType.TRACTOR,
        "gvwr_lb": 80_000,
        "cost_new": Decimal("165000"),
        "garaging_state": "OH",
        "garaging_postal_code": "43215",
    }
    data.update(kw)
    return Vehicle.model_validate(data)


def test_vehicle_normalises_vin_and_derives_class() -> None:
    v = _tractor()
    assert v.vin == "1M8GDM9AXKP042788"
    assert v.vin_valid
    assert v.vehicle_class == VehicleClass(8)
    assert v.requires_cdl
    assert v.is_power_unit


def test_vehicle_keeps_invalid_vin_for_data_quality_flagging() -> None:
    v = _tractor(vin="1M8GDM9A1KP042788")
    assert not v.vin_valid
    assert v.vin_issues == ["check_digit"]


def test_trailers_are_not_power_units() -> None:
    assert not _tractor(body_type=BodyType.TRAILER).is_power_unit


def test_vehicle_age() -> None:
    assert _tractor(model_year=2021).age_in(2026) == 5
    assert _tractor(model_year=2027).age_in(2026) == 0  # next model year sold early


def test_unknown_gvwr_has_no_class_and_no_cdl_requirement() -> None:
    v = _tractor(gvwr_lb=None)
    assert v.vehicle_class is None
    assert v.requires_cdl is None


def test_light_vehicle_does_not_require_cdl() -> None:
    assert _tractor(gvwr_lb=9_000, body_type=BodyType.PICKUP).requires_cdl is False


@pytest.mark.parametrize("state", ["oh", "Ohio", "O1"])
def test_garaging_state_must_be_a_two_letter_code(state: str) -> None:
    with pytest.raises(ValueError, match="garaging_state"):
        _tractor(garaging_state=state)


def test_model_year_bounds() -> None:
    with pytest.raises(ValueError, match="model_year"):
        _tractor(model_year=1979)
