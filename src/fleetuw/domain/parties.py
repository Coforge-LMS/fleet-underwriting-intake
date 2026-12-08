"""Parties on a submission: the producer (broker) and the named insured."""

import re

from pydantic import Field, field_validator

from fleetuw.domain.common import DomainModel, UsState


class Address(DomainModel):
    line1: str
    line2: str | None = None
    city: str
    state: UsState
    postal_code: str = Field(pattern=r"^\d{5}(?:-\d{4})?$")


class Producer(DomainModel):
    """The broker / agency that submitted the risk (ACORD 125 'Agency')."""

    name: str
    code: str | None = None
    contact_name: str | None = None
    email: str | None = Field(default=None, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    phone: str | None = None


class Insured(DomainModel):
    legal_name: str = Field(min_length=1)
    dba: str | None = None
    fein: str | None = None
    usdot_number: str | None = Field(default=None, pattern=r"^\d{1,8}$")
    mc_number: str | None = None
    naics: str | None = Field(default=None, pattern=r"^\d{2,6}$")
    mailing_address: Address | None = None
    years_in_business: int | None = Field(default=None, ge=0)

    @field_validator("fein")
    @classmethod
    def _fein(cls, v: str | None) -> str | None:
        if v is None:
            return v
        digits = v.replace("-", "")
        if not re.fullmatch(r"\d{9}", digits):
            raise ValueError("fein must be 9 digits (NN-NNNNNNN)")
        return f"{digits[:2]}-{digits[2:]}"

    @field_validator("mc_number")
    @classmethod
    def _mc(cls, v: str | None) -> str | None:
        if v is None:
            return v
        digits = re.sub(r"^MC[-\s]?", "", v.strip().upper())
        if not digits.isdigit():
            raise ValueError("mc_number must be MC followed by digits")
        return f"MC{digits}"
