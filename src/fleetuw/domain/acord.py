"""ACORD form editions and the form registry.

Two edition signals exist on real forms:
- the AcroForm field ``Form_EditionIdentifier_A``, e.g. ``ACORD 0125 2016-03r2 Acroform``;
- the printed footer, e.g. ``ACORD 125 (2016/03)``, which survives flattening and scanning.

The registry (``config/acord/forms.yaml`` → ``ref.acord_forms``) lists each supported
form edition with its field map file and repeating-row capacity. Supporting a new edition
is data only: an inventory JSON, a map YAML and a registry row (ADR-006).
"""

import math
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Final

import yaml
from pydantic import Field

from fleetuw.domain.common import DomainModel

_IDENTIFIER = re.compile(r"ACORD\s+0*(\d{2,4})\s+(\d{4})-(\d{2})")
_PRINTED = re.compile(r"ACORD\s+(\d{2,4})\s*\((\d{4})/(\d{2})\)")
EDITION_PATTERN: Final = r"^\d{4}/\d{2}$"


class FormEdition(DomainModel):
    form: str = Field(pattern=r"^\d{2,4}$")
    edition: str = Field(pattern=EDITION_PATTERN, description="YYYY/MM as printed on the form")

    @property
    def slug(self) -> str:
        """``acord125_2016-03``: the stem of the inventory and map file names."""
        return f"acord{self.form}_{self.edition.replace('/', '-')}"


def parse_edition_identifier(raw: str) -> FormEdition | None:
    """Parse the AcroForm ``Form_EditionIdentifier_A`` value."""
    m = _IDENTIFIER.search(raw)
    if not m:
        return None
    return FormEdition(form=m.group(1), edition=f"{m.group(2)}/{m.group(3)}")


def parse_printed_editions(text: str) -> list[FormEdition]:
    """Distinct ``ACORD nnn (YYYY/MM)`` footers in page text, in order of first appearance."""
    seen: dict[tuple[str, str], FormEdition] = {}
    for m in _PRINTED.finditer(text):
        key = (m.group(1), f"{m.group(2)}/{m.group(3)}")
        seen.setdefault(key, FormEdition(form=key[0], edition=key[1]))
    return list(seen.values())


class AcordFormSpec(FormEdition):
    """One registry row: a supported form edition."""

    title: str
    edition_identifier: str = Field(description="Exact Form_EditionIdentifier_A value")
    page_count: int = Field(ge=1)
    field_count: int = Field(ge=0)
    map_version: int = Field(ge=1, default=1)
    rows_per_page: dict[str, int] = Field(default_factory=dict)
    blank_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    active: bool = True

    @property
    def map_file(self) -> str:
        return f"{self.slug}.yaml"

    @property
    def inventory_file(self) -> str:
        return f"{self.slug}_fields.json"

    @property
    def object_key(self) -> str:
        """Path of the blank under the local cache (``.cache/acord``)."""
        return f"acord{self.form}/{self.edition.replace('/', '-')}.pdf"

    def pages_needed(self, group: str, rows: int) -> int:
        """Pages of this form needed to hold ``rows`` entries of a repeating group."""
        return max(1, math.ceil(rows / self.rows_per_page[group]))


class AcordFormRegistry:
    def __init__(self, forms: Iterable[AcordFormSpec]) -> None:
        self._forms: dict[tuple[str, str], AcordFormSpec] = {}
        for f in forms:
            key = (f.form, f.edition)
            if key in self._forms:
                raise ValueError(f"duplicate ACORD form edition {key}")
            self._forms[key] = f

    @classmethod
    def from_yaml(cls, path: Path) -> "AcordFormRegistry":
        data = yaml.safe_load(path.read_text())
        return cls(AcordFormSpec.model_validate(row) for row in data["forms"])

    def __iter__(self) -> Iterator[AcordFormSpec]:
        return iter(self._forms.values())

    def active(self) -> list[AcordFormSpec]:
        return [f for f in self._forms.values() if f.active]

    def get(self, form: str, edition: str) -> AcordFormSpec:
        try:
            return self._forms[(form, edition)]
        except KeyError:
            raise KeyError(f"ACORD {form} edition {edition} is not registered") from None

    def match_identifier(self, raw: str) -> AcordFormSpec | None:
        ed = parse_edition_identifier(raw)
        return None if ed is None else self._forms.get((ed.form, ed.edition))
