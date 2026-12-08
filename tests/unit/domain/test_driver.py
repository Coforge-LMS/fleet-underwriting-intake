"""Licence, CDL and age invariants (49 CFR 383.91, 391.11)."""

from datetime import date

import pytest

from fleetuw.domain.driver import (
    CdlClass,
    Driver,
    Endorsement,
    License,
    age_on,
    cdl_covers,
    driver_issues,
    minimum_age,
    required_cdl_class,
)
from tests.support.personas import AS_OF


@pytest.mark.parametrize(
    ("dob", "age"),
    [
        (date(2000, 12, 1), 26),  # birthday today
        (date(2000, 12, 2), 25),  # birthday tomorrow
        (date(2004, 2, 29), 22),  # leap-day birthday
        (date(2008, 12, 1), 18),
    ],
)
def test_age_on(dob: date, age: int) -> None:
    assert age_on(dob, AS_OF) == age


def test_minimum_age_interstate_vs_intrastate() -> None:
    assert minimum_age(interstate=True) == 21
    assert minimum_age(interstate=False) == 18


@pytest.mark.parametrize(
    ("gvwr", "gcwr", "towed", "expected"),
    [
        (10_000, None, None, None),  # light truck: no CDL
        (26_000, None, None, None),  # boundary: 26,000 lb needs no CDL
        (26_001, None, None, CdlClass.B),  # heavy straight truck
        (33_000, 40_000, 7_000, CdlClass.B),  # heavy truck towing a light trailer
        (20_000, 30_000, 10_001, CdlClass.A),  # combination over 26,001 with heavy trailer
        (20_000, 30_000, 10_000, None),  # towed unit not over 10,000 lb
        (80_000, 80_000, 45_000, CdlClass.A),  # tractor-trailer
    ],
)
def test_required_cdl_class(
    gvwr: int, gcwr: int | None, towed: int | None, expected: CdlClass | None
) -> None:
    assert required_cdl_class(gvwr, gcwr_lb=gcwr, towed_gvwr_lb=towed) == expected


def test_placarded_hazmat_or_16_passengers_needs_at_least_class_c() -> None:
    assert required_cdl_class(10_000, hazmat_placarded=True) is CdlClass.C
    assert required_cdl_class(10_000, passengers=16) is CdlClass.C
    assert required_cdl_class(10_000, passengers=15) is None


@pytest.mark.parametrize(
    ("held", "needed", "ok"),
    [
        (CdlClass.A, CdlClass.A, True),
        (CdlClass.A, CdlClass.B, True),
        (CdlClass.A, CdlClass.C, True),
        (CdlClass.B, CdlClass.A, False),
        (CdlClass.B, CdlClass.C, True),
        (CdlClass.C, CdlClass.B, False),
        (None, CdlClass.C, False),
        (None, None, True),
        (CdlClass.C, None, True),
    ],
)
def test_cdl_covers(held: CdlClass | None, needed: CdlClass | None, ok: bool) -> None:
    assert cdl_covers(held, needed) is ok


def _driver(**kw: object) -> Driver:
    data: dict[str, object] = {
        "driver_id": "D01",
        "first_name": "Dana",
        "last_name": "Ortiz",
        "date_of_birth": date(1985, 4, 12),
        "license": {
            "number": "OH1234567",
            "state": "OH",
            "cdl_class": "A",
            "endorsements": ["N", "T"],
            "issued_on": date(2010, 6, 1),
        },
    }
    data.update(kw)
    return Driver.model_validate(data)


def test_driver_model() -> None:
    d = _driver()
    assert d.license is not None
    assert d.license.cdl_class is CdlClass.A
    assert Endorsement.TANKER in d.license.endorsements
    assert d.age_on(AS_OF) == 41
    assert d.years_licensed(AS_OF) == 16
    assert d.full_name == "Dana Ortiz"


def test_clean_driver_has_no_issues() -> None:
    assert driver_issues(_driver(), gvwr_lb=80_000, interstate=True, as_of=AS_OF) == []


def test_under_21_interstate_driver_is_flagged() -> None:
    d = _driver(date_of_birth=date(2006, 1, 1))
    assert driver_issues(d, gvwr_lb=10_000, interstate=True, as_of=AS_OF) == ["under_min_age"]
    assert driver_issues(d, gvwr_lb=10_000, interstate=False, as_of=AS_OF) == []


def test_missing_cdl_for_heavy_vehicle_is_flagged() -> None:
    lic = License(number="OH7654321", state="OH", cdl_class=None)
    d = _driver(license=lic)
    assert driver_issues(d, gvwr_lb=80_000, interstate=True, as_of=AS_OF) == ["cdl_required"]


def test_class_b_driving_a_combination_is_flagged() -> None:
    lic = License(number="OH7654321", state="OH", cdl_class=CdlClass.B)
    d = _driver(license=lic)
    issues = driver_issues(
        d, gvwr_lb=20_000, gcwr_lb=80_000, towed_gvwr_lb=45_000, interstate=True, as_of=AS_OF
    )
    assert issues == ["cdl_class_insufficient"]


def test_hazmat_needs_h_or_x_endorsement() -> None:
    d = _driver()
    assert driver_issues(
        d, gvwr_lb=80_000, interstate=True, as_of=AS_OF, hazmat_placarded=True
    ) == ["hazmat_endorsement_missing"]
    assert d.license is not None
    lic = d.license.model_copy(update={"endorsements": [Endorsement.TANKER_HAZMAT]})
    assert (
        driver_issues(
            _driver(license=lic),
            gvwr_lb=80_000,
            interstate=True,
            as_of=AS_OF,
            hazmat_placarded=True,
        )
        == []
    )


def test_inactive_licence_is_flagged() -> None:
    lic = License(number="OH7654321", state="OH", cdl_class=CdlClass.A, status="SUSPENDED")
    issues = driver_issues(_driver(license=lic), gvwr_lb=80_000, interstate=True, as_of=AS_OF)
    assert issues == ["license_not_valid"]


def test_future_date_of_birth_is_rejected() -> None:
    with pytest.raises(ValueError, match="date_of_birth"):
        _driver(date_of_birth=date(2030, 1, 1))


def test_endorsements_are_deduplicated_and_sorted() -> None:
    lic = License(number="X1", state="TX", cdl_class=CdlClass.A, endorsements=["T", "N", "T"])
    assert lic.endorsements == [Endorsement.TANKER, Endorsement.DOUBLES_TRIPLES]
