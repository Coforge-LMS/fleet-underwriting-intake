"""Intake: a broker package in the inbox → a validated ``SubmissionExtract`` + DQ flags.

1. Read ``manifest.json``; every file is read through its manifest sha256 (tamper-evident).
2. Each PDF: identify the ACORD form and edition, then extract (AcroForm → text → vision).
   PDFs that are not ACORD forms (loss runs) are listed in the report and skipped.
3. The driver schedule (xlsx) fills in what the 127/163 do not carry.
4. Assemble, run the DQ checks, write ``artifacts/extraction/{sid}/{run_id}.json`` (the
   extract), then ``….report.json`` (per-document detail) *before* returning. The report
   goes last because callers read it as "this run is finished". The cost of every LLM call
   is in the report, billed even when the extract is unusable.

A transient LLM error (``LlmUnavailableError``) fails the whole run so the caller retries
it; any other error in one document fails only that document.

A plain async class with two callers, which both start from ``intake_input`` so a manifest
gets the same run id either way: the API's inbox webhook runs it in the background on-prem
(``fleetuw.api.inbox``), and the queue worker runs it on AWS (``fleetuw.worker``).
"""

import asyncio
import logging
from typing import Final

from opentelemetry.trace import Span
from pydantic import BaseModel, ConfigDict, Field

from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET
from fleetuw.config.settings import Settings
from fleetuw.contracts.activities import IntakeInput, IntakeResult
from fleetuw.contracts.cost import CostEntry, CostSummary
from fleetuw.contracts.errors import PermanentStageError
from fleetuw.contracts.idempotency import idempotency_key
from fleetuw.contracts.manifest import FileKind, ManifestFile, SubmissionManifest
from fleetuw.contracts.refs import ObjectRef
from fleetuw.documents.assemble import SourceDocument, assemble
from fleetuw.documents.package import AcordMaps
from fleetuw.documents.schedule import read_schedule
from fleetuw.documents.validate import dq_checks
from fleetuw.domain.acord import AcordFormRegistry
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import ExtractionPath
from fleetuw.observability.tracing import span
from fleetuw.ports.documents import (
    DocumentExtraction,
    DocumentExtractor,
    FormIdentification,
    FormIdentifier,
    PdfVariant,
)
from fleetuw.ports.llm import LlmUnavailableError
from fleetuw.ports.storage import ObjectNotFoundError, ObjectStore, get_model, put_model

log = logging.getLogger(__name__)

CONCURRENCY: Final = 4
# Part of every LLM idempotency key (``{sid}:intake:{file}.extract``).
STAGE: Final = "intake"
RUN_ID_LEN: Final = 12


def artifacts_base(submission_id: str, run_id: str) -> str:
    """``{base}.json`` is the extract, ``{base}.report.json`` the report (in ``artifacts``)."""
    return f"extraction/{submission_id}/{run_id}"


async def intake_input(store: ObjectStore, manifest_key: str) -> IntakeInput:
    """The run inputs for an inbox manifest (``{sid}/manifest.json`` in the inbox bucket).

    The run id is the manifest's sha256 prefix, so running the same manifest again rewrites
    the same ``artifacts/extraction/{sid}/{run_id}.*`` objects instead of making new ones.
    ``ObjectNotFoundError`` / ``ValidationError`` if the manifest is missing or invalid.
    """
    ref = await store.stat(INBOX_BUCKET, manifest_key)
    if ref is None:
        raise ObjectNotFoundError(f"{INBOX_BUCKET}/{manifest_key}")
    manifest = await get_model(store, ref, SubmissionManifest)
    return IntakeInput(
        submission_id=manifest.submission_id,
        run_id=ref.sha256[:RUN_ID_LEN],
        stage=STAGE,
        manifest_ref=ref,
    )


class IntakeFailedError(PermanentStageError):
    """No usable extract (e.g. no insured name anywhere). Not retryable: a human must look."""


class DocumentReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    identification: FormIdentification
    path: ExtractionPath | None = None
    fields: int = 0
    errors: list[str] = Field(default_factory=list)
    cost: CostSummary = Field(default_factory=CostSummary)


class IntakeReport(BaseModel):
    """Per-document detail behind an ``IntakeResult`` (written to the report)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    submission_id: str
    run_id: str
    documents: list[DocumentReport]
    other_documents: list[str] = Field(description="PDFs that are not ACORD forms")
    dq_flags: list[DqFlag]
    dq_details: dict[DqFlag, list[str]]
    conflicts: list[str]
    missing_items: dict[str, list[int]]
    rejected: list[str]
    dropped_rows: list[str]
    cost: CostSummary


class IntakeAgent:
    def __init__(
        self,
        *,
        object_store: ObjectStore,
        form_identifier: FormIdentifier,
        document_extractor: DocumentExtractor,
        registry: AcordFormRegistry,
        maps: AcordMaps,
        concurrency: int = CONCURRENCY,
    ) -> None:
        self._store = object_store
        self._identifier = form_identifier
        self._extractor = document_extractor
        self._registry = registry
        self._maps = maps
        self._gate = asyncio.Semaphore(concurrency)

    def _ref(self, manifest_ref: ObjectRef, f: ManifestFile) -> ObjectRef:
        prefix = manifest_ref.key.rsplit("/", 1)[0] + "/" if "/" in manifest_ref.key else ""
        return ObjectRef(
            bucket=manifest_ref.bucket,
            key=prefix + f.name,
            sha256=f.sha256,
            size=f.size,
            content_type=f.content_type,
        )

    async def _document(
        self, inp: IntakeInput, ref: ObjectRef, name: str
    ) -> tuple[DocumentReport, DocumentExtraction | None, list[CostEntry]]:
        async with self._gate:
            with span("extraction.document", **{"extraction.document": name}) as s:
                pdf = await self._store.get_bytes(ref)  # a changed file fails the whole run
                return await self._extract_document(inp, pdf, name, s)

    @staticmethod
    def _failed(
        inp: IntakeInput, name: str, ident: FormIdentification, spent: list[CostEntry], e: Exception
    ) -> tuple[DocumentReport, None, list[CostEntry]]:
        """One document failed; the others still make the extract and the report."""
        log.warning("intake %s: %s failed: %s: %s", inp.submission_id, name, type(e).__name__, e)
        error = f"{type(e).__name__}: {e}"
        report = DocumentReport(
            name=name, identification=ident, errors=[error], cost=CostSummary.of(spent)
        )
        return report, None, spent

    async def _extract_document(
        self, inp: IntakeInput, pdf: bytes, name: str, s: Span
    ) -> tuple[DocumentReport, DocumentExtraction | None, list[CostEntry]]:
        # RuntimeError: a PDF PyMuPDF cannot open, or a misconfigured LLM call
        # (LlmRequestError). LlmUnavailableError is transient: it fails the run, to be retried.
        try:
            ident = await self._identifier.identify(
                pdf,
                filename=name,
                idempotency_key=idempotency_key(inp.submission_id, inp.stage, f"{name}.identify"),
            )
        except LlmUnavailableError:
            raise
        except RuntimeError as e:
            # Variant and page count are unknown here; the error says why.
            unknown = FormIdentification(
                edition=None, variant=PdfVariant.SCANNED, method=None, page_count=1, confidence=0
            )
            return self._failed(inp, name, unknown, [], e)
        spent = list(ident.cost_entries)
        s.set_attributes(
            {"extraction.variant": str(ident.variant), "acord.identified": ident.acord}
        )
        if ident.edition is None:
            report = DocumentReport(name=name, identification=ident, cost=CostSummary.of(spent))
            return report, None, spent
        spec = self._registry.get(ident.edition.form, ident.edition.edition)
        s.set_attributes({"acord.form": spec.form, "acord.edition": spec.edition})
        try:
            got = await self._extractor.extract(
                pdf,
                form=spec,
                variant=ident.variant,
                idempotency_key=idempotency_key(inp.submission_id, inp.stage, f"{name}.extract"),
            )
        except LlmUnavailableError:
            raise
        except RuntimeError as e:
            return self._failed(inp, name, ident, spent, e)
        spent += got.cost_entries
        s.set_attributes(
            {
                "extraction.path": str(got.path),
                "extraction.fields": len(got.values),
                "extraction.errors": len(got.errors),
            }
        )
        report = DocumentReport(
            name=name,
            identification=ident,
            path=got.path,
            fields=len(got.values),
            errors=got.errors,
            cost=CostSummary.of(spent),
        )
        return report, got, spent

    async def run(self, inp: IntakeInput) -> IntakeResult:
        manifest = await get_model(self._store, inp.manifest_ref, SubmissionManifest)
        if manifest.submission_id != inp.submission_id:
            raise IntakeFailedError(
                f"manifest is for {manifest.submission_id}, not {inp.submission_id}"
            )
        pdfs = [f for f in manifest.files if f.kind is FileKind.PDF]
        sheets = [f for f in manifest.files if f.kind is FileKind.SPREADSHEET]
        # Before the PDFs: a bad sheet (MapError) must fail before any LLM spend.
        schedule = schedule_key = None
        if sheets:
            ref = self._ref(inp.manifest_ref, sheets[0])
            schedule = read_schedule(await self._store.get_bytes(ref))
            schedule_key = ref.key
        # A TaskGroup cancels the other documents when one raises, so none keeps spending.
        try:
            async with asyncio.TaskGroup() as tg:
                tasks = [
                    tg.create_task(self._document(inp, self._ref(inp.manifest_ref, f), f.name))
                    for f in pdfs
                ]
        except ExceptionGroup as eg:  # callers catch the document's own error type
            raise eg.exceptions[0] from eg
        results = [t.result() for t in tasks]
        spent = [e for _, _, entries in results for e in entries]
        sources = [
            SourceDocument(r.name, self._ref(inp.manifest_ref, f).key, got)
            for (r, got, _), f in zip(results, pdfs, strict=True)
            if got is not None
        ]
        assembly = assemble(sources, schedule=schedule, schedule_key=schedule_key)
        if schedule is not None:  # rows or cells the sheet could not read
            assembly.rejected += [f"{schedule_key}: {e}" for e in schedule.errors]

        reports = [r for r, _, _ in results]
        acord = [r for r in reports if r.identification.acord]
        forms = {(r.identification.edition.form, r.identification.edition.edition)
                 for r in acord if r.identification.edition}  # fmt: skip
        dq = dq_checks(
            assembly.extract,
            [self._maps.map_for(f, e) for f, e in sorted(forms)],
            unknown_documents=[
                r.name for r in acord if r.identification.edition is None and not r.errors
            ],
            failed_documents=[r.name for r in acord if r.fields == 0 and (r.path or r.errors)],
            dropped_rows=assembly.dropped_rows,
        )
        cost = CostSummary.of(spent)
        report = IntakeReport(
            submission_id=inp.submission_id,
            run_id=inp.run_id,
            documents=acord,
            other_documents=[r.name for r in reports if not r.identification.acord],
            dq_flags=dq.flags,
            dq_details=dq.details,
            conflicts=assembly.conflicts,
            missing_items=assembly.missing_items,
            rejected=assembly.rejected,
            dropped_rows=assembly.dropped_rows,
            cost=cost,
        )
        base = artifacts_base(inp.submission_id, inp.run_id)
        report_key = f"{base}.report.json"
        extract = assembly.extract
        if extract is None:
            await put_model(self._store, ARTIFACTS_BUCKET, report_key, report)
            raise IntakeFailedError(
                f"{inp.submission_id}: no usable extract ({'; '.join(assembly.errors)}); "
                f"see {ARTIFACTS_BUCKET}/{report_key}"
            )
        # The report last: its presence tells the worker and the API resume the run is done.
        extract_ref = await put_model(self._store, ARTIFACTS_BUCKET, f"{base}.json", extract)
        await put_model(self._store, ARTIFACTS_BUCKET, report_key, report)
        log.info("intake %s: %d documents, flags=%s, $%s", inp.submission_id, len(acord),
                 [f.value for f in dq.flags], cost.total_usd)  # fmt: skip
        return IntakeResult(
            extract_ref=extract_ref,
            path_per_doc={r.name: r.path for r in acord if r.path is not None},
            dq_flags=dq.flags,
            vehicle_count=len(extract.vehicles),
            driver_count=len(extract.drivers),
            cost=cost,
        )


def build(
    settings: Settings,
    object_store: ObjectStore,
    form_identifier: FormIdentifier,
    document_extractor: DocumentExtractor,
) -> IntakeAgent:
    registry = AcordFormRegistry.from_yaml(settings.config_dir / "acord" / "forms.yaml")
    return IntakeAgent(
        object_store=object_store,
        form_identifier=form_identifier,
        document_extractor=document_extractor,
        registry=registry,
        maps=AcordMaps.load(settings.config_dir / "acord", registry),
    )
