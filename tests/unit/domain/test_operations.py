"""Radius bands, hazmat classes and parties."""

import pytest

from fleetuw.domain.operations import HazmatClass, Operations, RadiusBand
from fleetuw.domain.parties import Address, Insured


@pytest.mark.parametrize(
    ("miles", "band"),
    [
        (0, RadiusBand.LOCAL),
        (49, RadiusBand.LOCAL),
        (50, RadiusBand.INTERMEDIATE),
        (200, RadiusBand.INTERMEDIATE),
        (201, RadiusBand.LONG_HAUL),
    ],
)
def test_radius_band_from_miles(miles: int, band: RadiusBand) -> None:
    assert RadiusBand.from_miles(miles) is band


def test_negative_radius_rejected() -> None:
    with pytest.raises(ValueError, match="radius"):
        RadiusBand.from_miles(-1)


def test_operations_flags_hazmat() -> None:
    ops = Operations(
        radius_band="INTERMEDIATE",
        max_radius_miles=180,
        commodities=["general freight"],
        hazmat_classes=[],
        interstate=True,
        operating_states=["OH", "PA"],
    )
    assert not ops.hauls_hazmat
    explosive = ops.model_copy(update={"hazmat_classes": [HazmatClass.EXPLOSIVES]})
    assert explosive.hauls_hazmat
    assert HazmatClass.EXPLOSIVES.value == 1


def test_radius_band_must_agree_with_miles() -> None:
    with pytest.raises(ValueError, match="radius_band"):
        Operations(radius_band="LOCAL", max_radius_miles=300, interstate=False)


@pytest.mark.parametrize("fein", ["12-3456789", "123456789"])
def test_fein_is_normalised(fein: str) -> None:
    insured = Insured(legal_name="Ridgeline Freight LLC", fein=fein)
    assert insured.fein == "12-3456789"


@pytest.mark.parametrize("fein", ["12-345678", "AB-3456789"])
def test_bad_fein_rejected(fein: str) -> None:
    with pytest.raises(ValueError, match="fein"):
        Insured(legal_name="X", fein=fein)


def test_usdot_is_digits_and_mc_is_normalised() -> None:
    i = Insured(legal_name="X", usdot_number="3123456", mc_number="mc-123456")
    assert i.mc_number == "MC123456"
    with pytest.raises(ValueError, match="usdot_number"):
        Insured(legal_name="X", usdot_number="12a")


def test_address_state_and_zip() -> None:
    a = Address(line1="1 Main St", city="Columbus", state="OH", postal_code="43215-1234")
    assert a.postal_code == "43215-1234"
    with pytest.raises(ValueError, match="postal_code"):
        Address(line1="1 Main St", city="Columbus", state="OH", postal_code="4321")
