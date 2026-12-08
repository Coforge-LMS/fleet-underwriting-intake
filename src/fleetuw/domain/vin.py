"""Vehicle Identification Number rules (49 CFR 565).

A VIN is 17 characters from ``VIN_ALPHABET`` (no I, O or Q). Position 9 is a check digit
computed from the others: transliterate letters to numbers, multiply by position weights,
sum, take the remainder mod 11 (10 is written ``X``).

Invalid VINs are *representable* on purpose: a bad check digit on a broker's schedule is a
data-quality flag (``DQ_INVALID_VIN``), not a parse failure.
"""

import re
from typing import Final

VIN_LENGTH: Final = 17
CHECK_DIGIT_INDEX: Final = 8
VIN_ALPHABET: Final = "0123456789ABCDEFGHJKLMNPRSTUVWXYZ"

_TRANSLITERATION: Final[dict[str, int]] = {
    **{str(d): d for d in range(10)},
    **dict(zip("ABCDEFGH", range(1, 9), strict=True)),
    **dict(zip("JKLMN", range(1, 6), strict=True)),
    "P": 7,
    "R": 9,
    **dict(zip("STUVWXYZ", range(2, 10), strict=True)),
}
_WEIGHTS: Final = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
_SEPARATORS = re.compile(r"[\s\-]+")


def normalise_vin(raw: str) -> str:
    """Upper-case and drop spaces and dashes; does not validate."""
    return _SEPARATORS.sub("", raw).upper()


def compute_check_digit(vin: str) -> str:
    """Check digit for a 17-character VIN; position 9 is ignored (may be a placeholder)."""
    if len(vin) != VIN_LENGTH:
        raise ValueError(f"a VIN has {VIN_LENGTH} characters, got {len(vin)}")
    total = 0
    for i, (ch, weight) in enumerate(zip(vin.upper(), _WEIGHTS, strict=True)):
        if i == CHECK_DIGIT_INDEX:
            continue
        if ch not in _TRANSLITERATION:
            raise ValueError(f"invalid VIN character {ch!r} at position {i + 1}")
        total += _TRANSLITERATION[ch] * weight
    remainder = total % 11
    return "X" if remainder == 10 else str(remainder)


def with_check_digit(vin: str) -> str:
    """Return ``vin`` with position 9 replaced by its correct check digit."""
    digit = compute_check_digit(vin)
    return vin[:CHECK_DIGIT_INDEX] + digit + vin[CHECK_DIGIT_INDEX + 1 :]


def vin_issues(vin: str) -> list[str]:
    """Problems with a (normalised) VIN: ``length``, ``characters`` or ``check_digit``."""
    issues: list[str] = []
    if len(vin) != VIN_LENGTH:
        issues.append("length")
    if any(ch not in VIN_ALPHABET for ch in vin):
        issues.append("characters")
    if not issues and compute_check_digit(vin) != vin[CHECK_DIGIT_INDEX]:
        issues.append("check_digit")
    return issues


def is_valid_vin(vin: str) -> bool:
    return not vin_issues(vin)
