"""Vehicle invariants: VIN normalisation, kept-invalid VINs, field bounds."""

from decimal import Decimal

import pytest

from fleetuw.domain.vehicle import BodyType, Vehicle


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


def test_vehicle_normalises_its_vin() -> None:
    assert _tractor().vin == "1M8GDM9AXKP042788"


def test_vehicle_keeps_invalid_vin_for_data_quality_flagging() -> None:
    v = _tractor(vin="1M8GDM9A1KP042788")
    assert v.vin_issues == ["check_digit"]


@pytest.mark.parametrize("state", ["oh", "Ohio", "O1"])
def test_garaging_state_must_be_a_two_letter_code(state: str) -> None:
    with pytest.raises(ValueError, match="garaging_state"):
        _tractor(garaging_state=state)


def test_model_year_bounds() -> None:
    with pytest.raises(ValueError, match="model_year"):
        _tractor(model_year=1979)
