"""Render a generated submission into its broker package: what ``fleetuw inbox drop`` writes.

A package is the cover email, the ACORD PDFs in the persona's inbox variant, the driver
schedule, the loss runs and ``manifest.json``. Everything is byte-deterministic for a given
scenario file, pattern file and blank set.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Final

from fleetuw.contracts.manifest import MANIFEST_NAME
from fleetuw.documents import acroform, variants
from fleetuw.documents.package import (
    AcordMaps,
    PlannedDocument,
    fill_document,
    package_context,
    plan_package,
)
from fleetuw.documents.schedule import write_schedule
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec
from fleetuw.ports.documents import PdfVariant
from fleetuw.seed import render
from fleetuw.seed.generate import GeneratedSubmission, need
from fleetuw.seed.scenarios import sub_seed

JSON: Final = "application/json"
SCHEDULE_NAME: Final = "driver_schedule.xlsx"
EMAIL_NAME: Final = "email.eml"

BlankSource = Callable[[AcordFormSpec], bytes]


def dumps(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True, default=str) + "\n").encode()


# ── ACORD documents ──────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class RenderedDocument:
    planned: PlannedDocument
    fillable: bytes = field(repr=False)
    values: dict[str, acroform.FieldValue] = field(repr=False)


class AcordRenderer:
    """Fills (and derives variants of) a submission's ACORD documents, memoised per submission."""

    def __init__(
        self, maps: AcordMaps, registry: AcordFormRegistry, blanks: BlankSource, *, seed: int
    ) -> None:
        self.maps = maps
        self.registry = registry
        self.blanks = blanks
        self.seed = seed
        self._filled: dict[str, list[RenderedDocument]] = {}
        self._variants: dict[tuple[str, str, PdfVariant], bytes] = {}

    def fillable(self, sub: GeneratedSubmission) -> list[RenderedDocument]:
        if sub.submission_id not in self._filled:
            plan = plan_package(sub.extract, self.maps)
            ctx = package_context(plan, sub.context)
            docs: list[RenderedDocument] = []
            for doc in plan:
                blank = self.blanks(self.registry.get(doc.form, doc.edition))
                pdf, values = fill_document(blank, doc, sub.extract, self.maps, ctx)
                docs.append(RenderedDocument(doc, pdf, values))
            self._filled[sub.submission_id] = docs
        return self._filled[sub.submission_id]

    def variant(self, sub: GeneratedSubmission, variant: PdfVariant) -> dict[str, bytes]:
        out: dict[str, bytes] = {}
        for doc in self.fillable(sub):
            name = doc.planned.filename
            key = (sub.submission_id, name, variant)
            if key not in self._variants:
                if variant is PdfVariant.FILLABLE:
                    self._variants[key] = doc.fillable
                elif variant is PdfVariant.FLATTENED:
                    self._variants[key] = variants.flatten(doc.fillable)
                else:
                    # Seeded by the ORIGINAL submission's data so a duplicate's scan matches.
                    self._variants[key] = variants.scan(
                        doc.fillable, seed=sub_seed(self.seed, "scan", sub.submission_id, name)
                    )
            out[name] = self._variants[key]
        return out


# ── package ──────────────────────────────────────────────────────────────────────────────
def driver_schedule(sub: GeneratedSubmission) -> bytes:
    drivers = sub.extract.model_dump(mode="json")["drivers"]
    created = sub.received_at.replace(tzinfo=None)
    return write_schedule(
        drivers, title=f"{sub.extract.insured.legal_name} drivers", created=created
    )


def loss_runs(sub: GeneratedSubmission, as_of: date) -> dict[str, bytes]:
    by_carrier: dict[str, list[Any]] = {}
    for period in sub.loss_periods:
        by_carrier.setdefault(period.carrier, []).append(period)
    return {
        f"loss_run_{render.slug(carrier)}.pdf": render.render_loss_run(
            carrier, sub.extract.insured, periods, as_of
        )
        for carrier, periods in sorted(by_carrier.items())
    }


def inbox_package(
    sub: GeneratedSubmission, renderer: AcordRenderer, as_of: date
) -> dict[str, tuple[bytes, str]]:
    """Every file of the broker package, manifest last (its key sorts last only by convention)."""
    files: dict[str, tuple[bytes, str]] = {
        name: (data, render.PDF)
        for name, data in renderer.variant(sub, sub.persona.inbox_variant).items()
    }
    files[SCHEDULE_NAME] = (driver_schedule(sub), render.XLSX)
    files.update({name: (data, render.PDF) for name, data in loss_runs(sub, as_of).items()})
    producer = need(sub.extract.producer, "producer")
    files[EMAIL_NAME] = (
        render.render_email(
            submission_id=sub.submission_id,
            sender_name=producer.contact_name or producer.name,
            sender_email=producer.email or "submissions@broker.example",
            insured_name=sub.extract.insured.legal_name,
            effective=need(need(sub.extract.policy, "policy").effective_date, "effective date"),
            received_at=sub.received_at,
            attachments=sorted(files),
        ),
        render.EML,
    )
    manifest = render.build_manifest(
        submission_id=sub.submission_id,
        broker_code=producer.code or "",
        insured_name=sub.extract.insured.legal_name,
        received_at=sub.received_at,
        files=files,
    )
    files[MANIFEST_NAME] = (dumps(manifest.model_dump(mode="json")), JSON)
    return files
