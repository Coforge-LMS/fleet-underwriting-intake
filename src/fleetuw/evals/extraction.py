"""Extraction accuracy against ground truth, per scenario x PDF variant x document.

Each document is scored against what that document actually carries: the AcroForm read of
its fillable original, through the same field map (so "truth" and "read" share one
normaliser). Spurious values count as errors. Key fields (VIN, DOB, licence number) must
match exactly. Thresholds: fillable 100%, flattened ≥ 98%, scanned ≥ 95%.

Idempotency keys mirror intake's (``{sid}:intake:{file}.extract``) when
the variant is the scenario's inbox variant; other variants use ``{sid}:eval-{variant}:…``.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from fleetuw.adapters.llm.decorators import BudgetExceededError
from fleetuw.contracts.idempotency import idempotency_key
from fleetuw.documents.extraction import flat_values
from fleetuw.documents.fieldmap import read_values
from fleetuw.documents.package import AcordMaps
from fleetuw.domain.acord import AcordFormRegistry
from fleetuw.observability.tracing import tracer
from fleetuw.ports.documents import DocumentExtractor, FormIdentifier, PdfVariant
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import GeneratedSubmission, World

KEY_FIELDS: Final = (".vin", ".date_of_birth", ".license.number")
THRESHOLDS: Final[dict[PdfVariant, float]] = {
    PdfVariant.FILLABLE: 1.0,
    PdfVariant.FLATTENED: 0.98,
    PdfVariant.SCANNED: 0.95,
}
RIDGELINE, SUMMIT, BAYOU, COASTAL = (
    "SUB-2026-0001",
    "SUB-2026-0002",
    "SUB-2026-0003",
    "SUB-2026-0008",
)
#: The default eval set. Free on local Ollama; it cost about $0.40 on a hosted model (2026-12-08).
DEFAULT_CASES: Final[tuple[tuple[str, PdfVariant], ...]] = (
    (RIDGELINE, PdfVariant.FLATTENED),
    (RIDGELINE, PdfVariant.SCANNED),
    (SUMMIT, PdfVariant.FLATTENED),
    (COASTAL, PdfVariant.SCANNED),
    (BAYOU, PdfVariant.SCANNED),
)


def stage_for(sub: GeneratedSubmission, variant: PdfVariant) -> str:
    return "intake" if variant is sub.persona.inbox_variant else f"eval-{variant.value}"


def with_fillable(cases: Sequence[tuple[str, PdfVariant]]) -> list[tuple[str, PdfVariant]]:
    """The cases plus the free fillable read of every scenario in them."""
    sids = dict.fromkeys(sid for sid, _ in cases)
    return [(sid, PdfVariant.FILLABLE) for sid in sids] + [
        c for c in cases if c[1] is not PdfVariant.FILLABLE
    ]


@dataclass
class DocResult:
    sid: str
    variant: PdfVariant
    filename: str
    form: str
    path: str
    expected: int
    correct: int
    spurious: int
    key_total: int
    key_exact: int
    identified: bool
    usd: Decimal
    input_tokens: int
    output_tokens: int
    seconds: float
    wrong: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def accuracy(self) -> float:
        denominator = self.expected + self.spurious
        return 1.0 if denominator == 0 else self.correct / denominator


@dataclass
class VariantSummary:
    variant: PdfVariant
    documents: int
    expected: int
    correct: int
    spurious: int
    key_total: int
    key_exact: int
    identified: int
    usd: Decimal
    input_tokens: int
    output_tokens: int

    @property
    def accuracy(self) -> float:
        d = self.expected + self.spurious
        return 1.0 if d == 0 else self.correct / d

    @property
    def threshold(self) -> float:
        return THRESHOLDS[self.variant]

    @property
    def passed(self) -> bool:
        return (
            self.accuracy >= self.threshold
            and self.key_exact == self.key_total
            and self.identified == self.documents
        )


def summarise(results: Sequence[DocResult]) -> list[VariantSummary]:
    out = []
    for variant in PdfVariant:
        rs = [r for r in results if r.variant is variant]
        if not rs:
            continue
        out.append(
            VariantSummary(
                variant=variant,
                documents=len(rs),
                expected=sum(r.expected for r in rs),
                correct=sum(r.correct for r in rs),
                spurious=sum(r.spurious for r in rs),
                key_total=sum(r.key_total for r in rs),
                key_exact=sum(r.key_exact for r in rs),
                identified=sum(r.identified for r in rs),
                usd=sum((r.usd for r in rs), Decimal(0)),
                input_tokens=sum(r.input_tokens for r in rs),
                output_tokens=sum(r.output_tokens for r in rs),
            )
        )
    return out


async def evaluate(
    cases: Sequence[tuple[str, PdfVariant]],
    *,
    world: World,
    renderer: AcordRenderer,
    registry: AcordFormRegistry,
    maps: AcordMaps,
    identifier: FormIdentifier,
    extractor: DocumentExtractor,
) -> tuple[list[DocResult], bool]:
    """The scored documents, and whether the spend cap stopped the run early (the documents
    scored before it are kept: they are paid for)."""
    results: list[DocResult] = []
    for sid, variant in cases:
        sub = world.by_id(sid)
        stage = stage_for(sub, variant)
        pdfs = renderer.variant(sub, variant)
        for doc in renderer.fillable(sub):
            name = doc.planned.filename
            spec = registry.get(doc.planned.form, doc.planned.edition)
            fmap = maps.map_for(spec.form, spec.edition)
            truth = flat_values(read_values(fmap, doc.values))
            started, started_ns = time.perf_counter(), time.time_ns()
            try:
                ident = await identifier.identify(
                    pdfs[name],
                    filename=name,
                    idempotency_key=idempotency_key(sid, stage, f"{name}.identify"),
                )
                got = await extractor.extract(
                    pdfs[name],
                    form=spec,
                    variant=variant,
                    idempotency_key=idempotency_key(sid, stage, f"{name}.extract"),
                )
            except BudgetExceededError:
                return results, True
            seconds = time.perf_counter() - started
            entries = [*ident.cost_entries, *got.cost_entries]
            wrong = sorted(
                k for k in set(truth) | set(got.values) if truth.get(k) != got.values.get(k)
            )
            keys = [k for k in truth if k.endswith(KEY_FIELDS)]
            result = DocResult(
                sid=sid,
                variant=variant,
                filename=name,
                form=spec.form,
                path=got.path.value,
                expected=len(truth),
                correct=sum(1 for k, v in truth.items() if got.values.get(k) == v),
                spurious=sum(1 for k in got.values if k not in truth),
                key_total=len(keys),
                key_exact=sum(1 for k in keys if got.values.get(k) == truth[k]),
                identified=ident.edition is not None
                and (ident.edition.form, ident.edition.edition) == (spec.form, spec.edition),
                usd=sum((e.usd for e in entries), Decimal(0)),
                input_tokens=sum(e.usage.input_tokens for e in entries if e.usage),
                output_tokens=sum(e.usage.output_tokens for e in entries if e.usage),
                seconds=seconds,
                wrong=[f"{k}: {got.values.get(k)!r} (want {truth.get(k)!r})" for k in wrong],
                errors=got.errors,
            )
            results.append(result)
            _trace_accuracy(result, started_ns)
    return results, False


def _trace_accuracy(r: DocResult, started_ns: int) -> None:
    """One ``extraction.eval`` span per document: field accuracy next to the run-path spans.

    Ground truth exists only here, so accuracy is never computed on the submission path.
    """
    attrs: dict[str, str | int | float | bool] = {
        "fleetuw.submission_id": r.sid,
        "extraction.document": r.filename,
        "extraction.variant": r.variant.value,
        "extraction.path": r.path,
        "acord.form": r.form,
        "acord.identified": r.identified,
        "extraction.field_accuracy": r.accuracy,
        "extraction.fields_expected": r.expected,
        "extraction.fields_correct": r.correct,
        "extraction.fields_spurious": r.spurious,
        "fleetuw.cost_usd": float(r.usd),
    }
    tracer().start_span("extraction.eval", attributes=attrs, start_time=started_ns).end()


def report_markdown(results: Sequence[DocResult], *, notes: Sequence[str] = ()) -> str:
    lines = [
        "# Extraction accuracy",
        "",
        "Generated by `fleetuw extraction eval` (live LLM). Each document is scored against "
        "the AcroForm read of its fillable original; spurious values count as errors; key "
        "fields (VIN, date of birth, licence number) must match exactly.",
        "",
        *notes,
        "",
        "## Summary",
        "",
        "| Variant | Docs | Fields | Accuracy | Threshold | Key fields exact | Identified | "
        "Tokens in / out | Cost (USD) | Result |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    for s in summarise(results):
        lines.append(
            f"| {s.variant.value} | {s.documents} | {s.expected} | {s.accuracy:.2%} | "
            f"{s.threshold:.0%} | {s.key_exact}/{s.key_total} | {s.identified}/{s.documents} | "
            f"{s.input_tokens:,} / {s.output_tokens:,} | {s.usd:.4f} | "
            f"{'pass' if s.passed else '**FAIL**'} |"
        )
    lines += [
        "",
        "## Per document",
        "",
        "| Scenario | Variant | Document | Path | Accuracy | Key fields | Cost (USD) |",
        "|---|---|---|---|---:|---:|---:|",
    ]
    for r in results:
        lines.append(
            f"| {r.sid} | {r.variant.value} | {r.filename} | {r.path} | {r.accuracy:.2%} | "
            f"{r.key_exact}/{r.key_total} | {r.usd:.4f} |"
        )
    misses = [r for r in results if r.wrong or r.errors]
    if misses:
        lines += ["", "## Misses", ""]
        for r in misses:
            lines.append(f"- **{r.sid} {r.variant.value} {r.filename}**")
            lines += [f"  - error: {e}" for e in r.errors]
            lines += [f"  - `{w}`" for w in r.wrong[:15]]
            if len(r.wrong) > 15:
                lines.append(f"  - … {len(r.wrong) - 15} more")
    return "\n".join(lines) + "\n"
