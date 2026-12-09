"""Document extractors: AcroForm (fillable), LLM text (flattened), LLM vision (scanned),
and ``VariantDispatchExtractor``, the ``document_extractor`` binding that routes by variant
and cascades text → vision when the text path fails or reads too little.

All paths end in the same ``read_values`` over the same field map, so a date or an amount is
normalised identically whichever way it was read.
"""

import logging
from enum import StrEnum
from typing import Any, Final

from fleetuw.config.settings import Settings, get_settings
from fleetuw.contracts.cost import CostEntry, CostSummary
from fleetuw.documents import acroform
from fleetuw.documents.extraction import completeness, flat_values, to_read_result
from fleetuw.documents.fieldmap import FieldMap, ReadResult, read_values
from fleetuw.documents.identify import PAGE_TOKENS, page_pngs, png_block
from fleetuw.documents.inventory import FieldInventory
from fleetuw.documents.llm_schema import output_model_for, to_acro_fields
from fleetuw.documents.package import AcordMaps
from fleetuw.documents.text import sorted_page_text
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec
from fleetuw.domain.extract import DocumentRef, ExtractionPath, FieldProvenance
from fleetuw.llm.models import ModelsConfig
from fleetuw.llm.prompts import load_prompt
from fleetuw.ports.documents import DocumentExtraction, ExtractionFailedError, PdfVariant
from fleetuw.ports.llm import LLMProvider, LlmRequest

log = logging.getLogger(__name__)

COMPLETENESS_THRESHOLD: Final = 0.9
#: Paths whose values are personal data the LLM must read (so they are not redacted).
PII_TARGETS: Final = ("date_of_birth", "license.number")


class _Forms:
    """Maps and inventories by form edition, loaded once."""

    def __init__(self, settings: Settings, registry: AcordFormRegistry | None) -> None:
        self.registry = registry or AcordFormRegistry.from_yaml(
            settings.config_dir / "acord" / "forms.yaml"
        )
        self.maps = AcordMaps.load(settings.config_dir / "acord", self.registry)
        self._contracts = settings.contracts_dir / "acord"
        self._pages: dict[tuple[str, str], dict[str, int]] = {}

    def map_for(self, spec: AcordFormSpec) -> FieldMap:
        return self.maps.map_for(spec.form, spec.edition)

    def pages(self, spec: AcordFormSpec) -> dict[str, int]:
        key = (spec.form, spec.edition)
        if key not in self._pages:
            inv = FieldInventory.load(self._contracts / spec.inventory_file)
            self._pages[key] = {f.name: f.page for f in inv.fields}
        return self._pages[key]


def _extraction(
    read: ReadResult,
    spec: AcordFormSpec,
    path: ExtractionPath,
    confidence: float,
    pages: dict[str, int],
    *,
    cost_entries: list[CostEntry] | None = None,
    errors: list[str] | None = None,
) -> DocumentExtraction:
    ref = DocumentRef(form=spec.form, edition=spec.edition)
    provenance = {
        flat: FieldProvenance(
            document=ref.model_copy(update={"page": pages.get(source)}),
            path=path,
            source_field=source,
            confidence=confidence,
        )
        for flat, source in read.provenance.items()
    }
    entries = list(cost_entries or [])
    return DocumentExtraction(
        path=path,
        values=flat_values(read),
        provenance=provenance,
        cost=CostSummary.of(entries),
        cost_entries=entries,
        errors=[*read.errors, *(errors or [])],
    )


class AcroFormExtractor:
    """Fillable PDFs: field values through the map. Deterministic, zero tokens."""

    def __init__(
        self, settings: Settings | None = None, *, registry: AcordFormRegistry | None = None
    ) -> None:
        self._forms = _Forms(settings or get_settings(), registry)

    def read(self, pdf: bytes, form: AcordFormSpec) -> ReadResult:
        return read_values(self._forms.map_for(form), acroform.read_fields(pdf))

    def _extract(self, pdf: bytes, form: AcordFormSpec) -> DocumentExtraction:
        pages = {a.name: a.page for a in acroform.inventory(pdf)}
        return _extraction(self.read(pdf, form), form, ExtractionPath.ACROFORM, 1.0, pages)

    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction:
        return await acroform.on_pdf_thread(self._extract, pdf, form)


class LlmMode(StrEnum):
    TEXT = "text"
    VISION = "vision"


class LlmFormExtractor:
    """Flattened (text layer) or scanned (PDF vision) forms, answered against the map's
    structured-output model and decoded by ``read_values``."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_provider: LLMProvider,
        mode: LlmMode,
        registry: AcordFormRegistry | None = None,
        models: ModelsConfig | None = None,
    ) -> None:
        s = settings or get_settings()
        self._forms = _Forms(s, registry)
        self._llm = llm_provider
        self._mode = mode
        self._tier = f"extract_{mode.value}"
        self._models = models or ModelsConfig.from_yaml(s.models_file)
        self._system = load_prompt(s, self._tier)
        self._ask = load_prompt(s, "extract.user")

    @property
    def path(self) -> ExtractionPath:
        return ExtractionPath.TEXT_LLM if self._mode is LlmMode.TEXT else ExtractionPath.VISION_LLM

    def _content(self, pdf: bytes) -> list[dict[str, Any]]:
        if self._mode is LlmMode.VISION:
            images = [png_block(png) for png in page_pngs(pdf)]
            return [*images, {"type": "text", "text": self._ask}]
        pages = sorted_page_text(pdf)
        if not any(p.strip() for p in pages):
            raise ExtractionFailedError("no text layer")
        blocks = [
            {"type": "text", "text": f"--- page {i} ---\n{text.strip()}"}
            for i, text in enumerate(pages, start=1)
        ]
        return [*blocks, {"type": "text", "text": self._ask}]

    @staticmethod
    def _check_fits(content: list[dict[str, Any]], window: int | None, max_tokens: int) -> None:
        """Fail a read whose page images cannot fit the context: Ollama would silently drop the
        start of the prompt (the system prompt included) and still answer."""
        pages = sum(1 for b in content if b["type"] == "image")
        if window and pages * PAGE_TOKENS > window - max_tokens:
            raise ExtractionFailedError(
                f"{pages} pages (~{pages * PAGE_TOKENS} tokens) do not fit the {window}-token "
                f"context with {max_tokens} reserved for the answer"
            )

    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction:
        fmap = self._forms.map_for(form)
        model = output_model_for(fmap)
        tier = self._models.tier(self._tier)
        reads_pii = any(
            e.path and e.path.endswith(PII_TARGETS)
            for e in [*fmap.entries, *(e for g in fmap.groups for e in g.entries)]
        )
        content = await acroform.on_pdf_thread(self._content, pdf)
        self._check_fits(content, tier.context_window, tier.max_tokens)
        request = LlmRequest(
            model=tier.model,
            system=self._system.format(form=form.form, title=form.title, edition=form.edition),
            messages=[{"role": "user", "content": content}],
            max_tokens=tier.max_tokens,
            tier=self._tier,
            idempotency_key=idempotency_key,
            redact_pii=not reads_pii,
        )
        result = await self._llm.parse(request, model)
        entries = [result.cost] if result.cost is not None else []
        if result.value is None:
            raise ExtractionFailedError(
                f"{self._mode.value} path: no answer (stop_reason={result.stop_reason})",
                cost_entries=entries,
            )
        fields, errors = to_acro_fields(fmap, result.value)
        conf = self._models.confidence
        confidence = conf.text_llm if self._mode is LlmMode.TEXT else conf.vision_llm
        read = read_values(fmap, fields)
        return _extraction(
            read,
            form,
            self.path,
            confidence,
            self._forms.pages(form),
            cost_entries=entries,
            errors=errors,
        )


class VariantDispatchExtractor:
    """``document_extractor``: fillable → AcroForm; flattened → text, escalating to vision
    on failure or low completeness; scanned → vision. A failed vision read returns an empty
    extraction with an error (the intake raises ``DQ_LOW_CONFIDENCE``), never an exception."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_provider: LLMProvider | None = None,
        registry: AcordFormRegistry | None = None,
        models: ModelsConfig | None = None,
        threshold: float = COMPLETENESS_THRESHOLD,
    ) -> None:
        s = settings or get_settings()
        reg = registry or AcordFormRegistry.from_yaml(s.config_dir / "acord" / "forms.yaml")
        self._acro = AcroFormExtractor(s, registry=reg)
        self._forms = _Forms(s, reg)
        self._threshold = threshold
        self._text: LlmFormExtractor | None = None
        self._vision: LlmFormExtractor | None = None
        if llm_provider is not None:
            m = models or ModelsConfig.from_yaml(s.models_file)
            kw: dict[str, Any] = {"llm_provider": llm_provider, "registry": reg, "models": m}
            self._text = LlmFormExtractor(s, mode=LlmMode.TEXT, **kw)
            self._vision = LlmFormExtractor(s, mode=LlmMode.VISION, **kw)

    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction:
        kw: dict[str, Any] = {"form": form, "variant": variant}
        if variant is PdfVariant.FILLABLE:
            return await self._acro.extract(pdf, idempotency_key=idempotency_key, **kw)
        if self._text is None or self._vision is None:
            return self._empty(form, variant, ["no LLM bound for a non-fillable PDF"], [])
        spent: list[CostEntry] = []
        notes: list[str] = []
        if variant is PdfVariant.FLATTENED:
            try:
                got = await self._text.extract(pdf, idempotency_key=idempotency_key, **kw)
            except ExtractionFailedError as e:
                spent += e.cost_entries
                notes.append(f"text path failed ({e}); escalated to vision")
            else:
                fmap = self._forms.map_for(form)
                score = completeness(fmap, _as_read(fmap, got))
                if score >= self._threshold:
                    return got
                spent += got.cost_entries
                notes.append(f"text path {score:.0%} complete; escalated to vision")
            idempotency_key = f"{idempotency_key}.vision"
        try:
            got = await self._vision.extract(pdf, idempotency_key=idempotency_key, **kw)
        except ExtractionFailedError as e:
            return self._empty(form, variant, [*notes, f"vision path failed ({e})"],
                               [*spent, *e.cost_entries])  # fmt: skip
        if not spent and not notes:
            return got
        entries = [*spent, *got.cost_entries]
        return got.model_copy(
            update={
                "cost_entries": entries,
                "cost": CostSummary.of(entries),
                "errors": [*notes, *got.errors],
            }
        )

    def _empty(
        self, form: AcordFormSpec, variant: PdfVariant, errors: list[str], entries: list[CostEntry]
    ) -> DocumentExtraction:
        log.warning("ACORD %s (%s) %s: %s", form.form, form.edition, variant, "; ".join(errors))
        path = (
            ExtractionPath.TEXT_LLM
            if variant is PdfVariant.FLATTENED
            else ExtractionPath.VISION_LLM
        )
        return DocumentExtraction(
            path=path,
            values={},
            provenance={},
            cost=CostSummary.of(entries),
            cost_entries=entries,
            errors=errors,
        )


def _as_read(fmap: FieldMap, got: DocumentExtraction) -> ReadResult:
    groups = {g.path for g in fmap.groups}
    sources = {k: p.source_field or "" for k, p in got.provenance.items()}
    return to_read_result(got.values, sources, groups)
