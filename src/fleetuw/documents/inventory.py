"""Field inventories of the ACORD blanks and the local blank cache.

``fleetuw acord inventory`` writes ``contracts/acord/{slug}_fields.json`` per registered
edition: field names, types, pages, rects, max lengths and checkbox on-values. It holds
metadata only, never form text, so it is committed (ADR-006). Maps are checked against it
in tests without the copyrighted blanks.
"""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from fleetuw.documents import acroform
from fleetuw.documents.acroform import AcroField
from fleetuw.domain.acord import AcordFormSpec


class FieldInventory(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    form: str
    edition: str
    edition_identifier: str
    blank_sha256: str
    page_count: int = Field(ge=1)
    field_count: int = Field(ge=0)
    fields: list[AcroField]

    @classmethod
    def load(cls, path: Path) -> "FieldInventory":
        return cls.model_validate_json(path.read_text())

    def dump(self) -> str:
        """Stable JSON, one field per line (reviewable diffs when an edition changes)."""
        head = json.dumps(self.model_dump(mode="json", exclude={"fields"}), indent=1)
        rows = ",\n".join(f"  {json.dumps(f.model_dump(mode='json'))}" for f in self.fields)
        return f'{head[:-2]},\n "fields": [\n{rows}\n ]\n}}\n'


class BlankMismatchError(ValueError):
    """A cached or downloaded blank does not match the registry's sha256."""


def build_inventory(spec: AcordFormSpec, pdf: bytes) -> FieldInventory:
    digest = hashlib.sha256(pdf).hexdigest()
    if digest != spec.blank_sha256:
        raise BlankMismatchError(f"ACORD {spec.form} ({spec.edition}): sha256 {digest}")
    fields = acroform.inventory(pdf)
    return FieldInventory(
        form=spec.form,
        edition=spec.edition,
        edition_identifier=spec.edition_identifier,
        blank_sha256=digest,
        page_count=acroform.page_count(pdf),
        field_count=len(fields),
        fields=fields,
    )


class BlankCache:
    """Git-ignored local copies of the blanks, at ``{root}/{spec.object_key}``."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path_for(self, spec: AcordFormSpec) -> Path:
        return self.root / spec.object_key

    def get(self, spec: AcordFormSpec) -> bytes | None:
        """The cached blank if present and intact, else ``None``."""
        path = self.path_for(spec)
        if not path.is_file():
            return None
        data = path.read_bytes()
        return data if hashlib.sha256(data).hexdigest() == spec.blank_sha256 else None

    def put(self, spec: AcordFormSpec, data: bytes) -> Path:
        digest = hashlib.sha256(data).hexdigest()
        if digest != spec.blank_sha256:
            raise BlankMismatchError(
                f"ACORD {spec.form} ({spec.edition}): expected {spec.blank_sha256}, got {digest}"
            )
        path = self.path_for(spec)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path
