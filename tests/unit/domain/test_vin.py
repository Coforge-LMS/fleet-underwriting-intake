"""VIN check digit (49 CFR 565.15) and format rules."""

import string

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fleetuw.domain.vin import (
    VIN_ALPHABET,
    compute_check_digit,
    is_valid_vin,
    normalise_vin,
    vin_issues,
    with_check_digit,
)

# Published example VINs whose 9th character is a correct check digit.
KNOWN_VALID = ["1M8GDM9AXKP042788", "11111111111111111"]


@pytest.mark.parametrize("vin", KNOWN_VALID)
def test_known_valid_vins(vin: str) -> None:
    assert compute_check_digit(vin) == vin[8]
    assert is_valid_vin(vin)
    assert vin_issues(vin) == []


def test_check_digit_x_for_remainder_ten() -> None:
    assert compute_check_digit("1M8GDM9A_KP042788") == "X"


def test_wrong_check_digit_is_reported() -> None:
    bad = "1M8GDM9A1KP042788"
    assert not is_valid_vin(bad)
    assert vin_issues(bad) == ["check_digit"]


@pytest.mark.parametrize(
    ("vin", "issue"),
    [
        ("1M8GDM9AXKP04278", "length"),  # 16 chars
        ("1M8GDM9AXKP0427888", "length"),  # 18 chars
        ("1M8GDM9AXKPO42788", "characters"),  # letter O is never used
        ("IM8GDM9AXKP042788", "characters"),  # letter I is never used
        ("QM8GDM9AXKP042788", "characters"),  # letter Q is never used
    ],
)
def test_format_issues(vin: str, issue: str) -> None:
    assert issue in vin_issues(vin)
    assert not is_valid_vin(vin)


def test_normalise_strips_and_uppercases() -> None:
    assert normalise_vin("  1m8gdm9axkp042788 ") == "1M8GDM9AXKP042788"
    assert normalise_vin("1M8 GDM9-AXKP042788") == "1M8GDM9AXKP042788"


def test_alphabet_excludes_i_o_q() -> None:
    assert not {"I", "O", "Q"} & set(VIN_ALPHABET)
    assert set(string.digits) <= set(VIN_ALPHABET)


vin_bodies = st.text(alphabet=VIN_ALPHABET, min_size=17, max_size=17)


@given(vin_bodies)
def test_with_check_digit_always_yields_a_valid_vin(body: str) -> None:
    vin = with_check_digit(body)
    assert len(vin) == 17
    assert is_valid_vin(vin)
    assert vin[:8] == body[:8]
    assert vin[9:] == body[9:]


@given(vin_bodies)
def test_check_digit_is_a_digit_or_x(body: str) -> None:
    assert compute_check_digit(body) in set(string.digits) | {"X"}


def test_compute_check_digit_rejects_malformed_input() -> None:
    with pytest.raises(ValueError, match="17"):
        compute_check_digit("123")
