"""Shared building blocks for domain models: immutable base model and constrained types."""

from decimal import ROUND_HALF_EVEN, Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

UsState = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
"""Two-letter USPS state code, upper case (e.g. ``OH``)."""

Money = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=2)]
"""Non-negative US dollars with cents. Money is always ``Decimal``, never ``float``."""

SemVer = Annotated[str, StringConstraints(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")]

RATIO_PLACES = Decimal("0.0001")
CENTS = Decimal("0.01")


class DomainModel(BaseModel):
    """Base for domain value objects: immutable, strict about unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)


def ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    """``numerator / denominator`` to 4 places (banker's rounding); ``None`` if undefined."""
    if denominator == 0:
        return None
    return (numerator / denominator).quantize(RATIO_PLACES, rounding=ROUND_HALF_EVEN)


def cents(value: Decimal) -> Decimal:
    return value.quantize(CENTS, rounding=ROUND_HALF_EVEN)
