"""Broker packages: which ACORD documents a submission needs, and filling them.

``config/acord/package.yaml`` lists the documents in order. A document with a ``group``
takes the next rows of that repeating group (drivers, vehicles); with ``repeat`` it spills
onto as many copies as needed (``acord129_p1.pdf`` … ``_p10.pdf`` for 48 vehicles). The
layout and the per-edition maps are data, so a new edition needs no code (ADR-006).
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetuw.documents import acroform
from fleetuw.documents.fieldmap import FieldMap, fields_for
from fleetuw.documents.schedule import PATHS as SCHEDULE_PATHS
from fleetuw.domain.acord import AcordFormRegistry, FormEdition
from fleetuw.domain.extract import SubmissionExtract


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class LayoutDocument(_Model):
    form: str
    edition: str
    file: str = Field(description="File name; '{page}' is replaced for repeating documents")
    group: str | None = None
    repeat: bool = False
    min_pages: int = Field(default=1, ge=0)

    @model_validator(mode="after")
    def _page_placeholder(self) -> Self:
        if self.repeat != ("{page}" in self.file):
            raise ValueError(f"{self.file}: '{{page}}' is required exactly when repeat is set")
        if self.repeat and self.group is None:
            raise ValueError(f"{self.file}: a repeating document needs a group")
        return self

    @property
    def edition_key(self) -> FormEdition:
        return FormEdition(form=self.form, edition=self.edition)


class PackageLayout(_Model):
    documents: list[LayoutDocument] = Field(min_length=1)
    required_paths: list[str] = Field(
        description="Extract paths every package must carry; '[]' marks a list item"
    )

    @classmethod
    def from_yaml(cls, path: Path) -> "PackageLayout":
        return cls.model_validate(yaml.safe_load(path.read_text()))


class PlannedDocument(_Model):
    form: str
    edition: str
    filename: str
    page: int = Field(ge=1, description="Copy number of this form within the package")
    pages: int = Field(ge=1, description="Copies of this form in the package")
    items: dict[str, list[int]] = Field(default_factory=dict)


@dataclass
class AcordMaps:
    """The package layout plus the field map of every edition it uses."""

    layout: PackageLayout
    maps: dict[tuple[str, str], FieldMap]

    @classmethod
    def load(cls, acord_dir: Path, registry: AcordFormRegistry) -> "AcordMaps":
        layout = PackageLayout.from_yaml(acord_dir / "package.yaml")
        maps: dict[tuple[str, str], FieldMap] = {}
        for doc in layout.documents:
            spec = registry.get(doc.form, doc.edition)
            fmap = FieldMap.from_yaml(acord_dir / spec.map_file)
            if (fmap.form, fmap.edition) != (doc.form, doc.edition):
                raise ValueError(f"{spec.map_file} declares {fmap.form} {fmap.edition}")
            maps[(doc.form, doc.edition)] = fmap
        return cls(layout=layout, maps=maps)

    def map_for(self, form: str, edition: str) -> FieldMap:
        return self.maps[(form, edition)]

    def capacity(self, doc: LayoutDocument) -> int:
        if doc.group is None:
            return 0
        g = self.map_for(doc.form, doc.edition).group(doc.group)
        if g is None:
            raise ValueError(f"ACORD {doc.form} map has no group {doc.group!r}")
        return len(g.rows)

    def unmapped_required(self) -> list[str]:
        """Required paths no map (or the driver schedule) can fill."""
        mapped: set[str] = set()
        for fmap in self.maps.values():
            mapped.update(e.path for e in fmap.entries if e.path)
            for g in fmap.groups:
                mapped.update(f"{g.path}[].{e.path}" for e in g.entries if e.path)
        mapped.update(f"drivers[].{p}" for p in SCHEDULE_PATHS)
        return [p for p in self.layout.required_paths if p not in mapped]


def plan_package(extract: SubmissionExtract, maps: AcordMaps) -> list[PlannedDocument]:
    """Documents (and the rows on each) needed to carry ``extract``."""
    counts = {"drivers": len(extract.drivers), "vehicles": len(extract.vehicles)}
    cursor = dict.fromkeys(counts, 0)
    planned: list[PlannedDocument] = []
    for doc in maps.layout.documents:
        if doc.group is None:
            planned.append(_planned(doc, 1, 1, {}))
            continue
        cap = maps.capacity(doc)
        remaining = counts[doc.group] - cursor[doc.group]
        pages = math.ceil(remaining / cap) if doc.repeat else min(1, remaining)
        pages = max(pages, doc.min_pages)
        for p in range(1, pages + 1):
            take = min(cap, counts[doc.group] - cursor[doc.group])
            rows = list(range(cursor[doc.group], cursor[doc.group] + take))
            cursor[doc.group] += take
            planned.append(_planned(doc, p, pages, {doc.group: rows} if rows else {}))
    left = {g: counts[g] - cursor[g] for g in counts if counts[g] > cursor[g]}
    if left:
        raise ValueError(f"package layout cannot hold {left}")
    return planned


def _planned(
    doc: LayoutDocument, page: int, pages: int, items: dict[str, list[int]]
) -> PlannedDocument:
    return PlannedDocument(
        form=doc.form,
        edition=doc.edition,
        filename=doc.file.replace("{page}", str(page)),
        page=page,
        pages=pages,
        items=items,
    )


def package_context(plan: Sequence[PlannedDocument], base: Mapping[str, Any]) -> dict[str, Any]:
    """Fill-only context: the caller's values plus attachment flags derived from the plan."""
    forms = {d.form for d in plan}
    return {
        **base,
        "driver_schedule_attached": "163" in forms,
        "vehicle_schedule_attached": "129" in forms,
    }


def fill_document(
    blank: bytes,
    doc: PlannedDocument,
    extract: SubmissionExtract,
    maps: AcordMaps,
    context: Mapping[str, Any],
) -> tuple[bytes, dict[str, acroform.FieldValue]]:
    """Fill one planned document; returns the PDF and the values written."""
    data = extract.model_dump(mode="json", exclude={"provenance"})
    items = {g: [(i, data[g][i]) for i in idx] for g, idx in doc.items.items()}
    fmap = maps.map_for(doc.form, doc.edition)
    values = fields_for(fmap, data, items=items, context=context)
    return acroform.fill(blank, values), values
