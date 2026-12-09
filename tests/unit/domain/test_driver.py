"""Licence and age invariants (49 CFR 383.91)."""

from datetime import date

import pytest

from fleetuw.domain.driver import (
    CdlClass,
    Driver,
    Endorsement,
    License,
    age_on,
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


def test_future_date_of_birth_is_rejected() -> None:
    with pytest.raises(ValueError, match="date_of_birth"):
        _driver(date_of_birth=date(2030, 1, 1))


def test_endorsements_are_deduplicated_and_sorted() -> None:
    lic = License(number="X1", state="TX", cdl_class=CdlClass.A, endorsements=["T", "N", "T"])
    assert lic.endorsements == [Endorsement.TANKER, Endorsement.DOUBLES_TRIPLES]
