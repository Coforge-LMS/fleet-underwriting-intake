"""Document extractors: AcroForm (fillable) and LLM vision (flattened and scanned), and
``VariantDispatchExtractor``, the ``document_extractor`` binding that routes by variant.

Flattened PDFs are read from page images too: in the local Qwen3-VL eval (2026-12-09) vision
beat the text layer (98.9% vs 96.7%), which loses table geometry and swapped driver dates.
The text layer still checks the VINs the model read (``unverified_vins``).

All paths end in the same ``read_values`` over the same field map, so a date or an amount is
normalised identically whichever way it was read.
"""

import json
import logging
from collections.abc import Collection
from typing import Any, Final

from fleetuw.config.settings import Settings, get_settings
from fleetuw.contracts.cost import CostEntry, CostSummary
from fleetuw.documents import acroform
from fleetuw.documents.extraction import flat_values, unverified_vins
from fleetuw.documents.fieldmap import FieldMap, ReadResult, read_values
from fleetuw.documents.identify import PAGE_DPI, PAGE_TOKENS, page_images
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

TIER: Final = "extract_vision"
#: Paths whose values are personal data the LLM must read (so they are not redacted).
PII_TARGETS: Final = ("date_of_birth", "license.number")
#: Confidence of a VIN the page does not confirm: below the DQ threshold, so a person checks it.
UNVERIFIED_CONFIDENCE: Final = 0.0


class _Forms:
    """Maps and inventories by form edition, loaded once."""

    def __init__(
        self, settings: Settings, registry: AcordFormRegistry | None, maps: AcordMaps | None
    ) -> None:
        self.registry = registry or AcordFormRegistry.from_yaml(
            settings.config_dir / "acord" / "forms.yaml"
        )
        self.maps = maps or AcordMaps.load(settings.config_dir / "acord", self.registry)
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
    unverified: Collection[str] = (),
) -> DocumentExtraction:
    ref = DocumentRef(form=spec.form, edition=spec.edition)
    provenance = {
        flat: FieldProvenance(
            document=ref.model_copy(update={"page": pages.get(source)}),
            path=path,
            source_field=source,
            confidence=UNVERIFIED_CONFIDENCE if flat in unverified else confidence,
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
        self,
        settings: Settings | None = None,
        *,
        registry: AcordFormRegistry | None = None,
        maps: AcordMaps | None = None,
    ) -> None:
        self._forms = _Forms(settings or get_settings(), registry, maps)

    def read(self, pdf: bytes, form: AcordFormSpec) -> ReadResult:
        return read_values(self._forms.map_for(form), acroform.read_fields(pdf))

    def _extract(self, pdf: bytes, form: AcordFormSpec) -> DocumentExtraction:
        pages = {a.name: a.page for a in acroform.inventory(pdf)}
        return _extraction(self.read(pdf, form), form, ExtractionPath.ACROFORM, 1.0, pages)

    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction:
        return await acroform.on_pdf_thread(self._extract, pdf, form)


class LlmFormExtractor:
    """Flattened and scanned forms: one image per page, answered against the map's
    structured-output model and decoded by ``read_values``. A VIN the page does not confirm
    gets confidence 0, so intake flags it for a person to check."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_provider: LLMProvider,
        registry: AcordFormRegistry | None = None,
        maps: AcordMaps | None = None,
        models: ModelsConfig | None = None,
    ) -> None:
        s = settings or get_settings()
        self._forms = _Forms(s, registry, maps)
        self._llm = llm_provider
        self._models = models or ModelsConfig.from_yaml(s.models_path)
        self._system = load_prompt(s, TIER)
        self._ask = load_prompt(s, "extract.user")

    @staticmethod
    def _inputs(
        pdf: bytes, variant: PdfVariant, max_bytes: int | None
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """The page images, and the text layer VINs are checked against (blank for a scan)."""
        try:
            images = page_images(pdf, dpi=PAGE_DPI[variant], max_bytes=max_bytes)
        except ValueError as e:  # too many pages for the provider's request limit
            raise ExtractionFailedError(str(e)) from e
        return images, sorted_page_text(pdf)

    @staticmethod
    def _check_fits(pages: int, window: int | None, max_tokens: int) -> None:
        """Fail a read whose page images cannot fit the context: Ollama would silently drop the
        start of the prompt (the system prompt included) and still answer."""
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
        tier = self._models.tier(TIER)
        reads_pii = any(
            e.path and e.path.endswith(PII_TARGETS)
            for e in [*fmap.entries, *(e for g in fmap.groups for e in g.entries)]
        )
        pages = await acroform.on_pdf_thread(acroform.page_count, pdf)
        self._check_fits(pages, tier.context_window, tier.max_tokens)  # before rendering a page
        cap = self._models.max_request_mb
        max_bytes = int(cap * 1_000_000) if cap else None
        images, text = await acroform.on_pdf_thread(self._inputs, pdf, variant, max_bytes)
        # The schema goes in the prompt: constrained decoding (Ollama ``format``) never shows
        # the model its field descriptions. Worth +9 points on a scanned page in the local eval.
        ask = self._ask.format(schema=json.dumps(model.model_json_schema()))
        request = LlmRequest(
            model=tier.model,
            system=self._system.format(form=form.form, title=form.title, edition=form.edition),
            messages=[{"role": "user", "content": [*images, {"type": "text", "text": ask}]}],
            max_tokens=tier.max_tokens,
            tier=TIER,
            idempotency_key=idempotency_key,
            redact_pii=not reads_pii,
        )
        result = await self._llm.parse(request, model)
        entries = [result.cost] if result.cost is not None else []
        if result.value is None:
            raise ExtractionFailedError(
                f"no answer (stop_reason={result.stop_reason})", cost_entries=entries
            )
        fields, errors = to_acro_fields(fmap, result.value)
        read = read_values(fmap, fields)
        values = flat_values(read)
        unverified = unverified_vins(values, text)
        errors += [f"{k} {values[k]}: not confirmed by the page; needs review" for k in unverified]
        return _extraction(
            read,
            form,
            ExtractionPath.VISION_LLM,
            self._models.confidence.vision_llm,
            self._forms.pages(form),
            cost_entries=entries,
            errors=errors,
            unverified=unverified,
        )


class VariantDispatchExtractor:
    """``document_extractor``: fillable → AcroForm; flattened and scanned → page images and
    the LLM. A failed read returns an empty extraction with an error (the intake raises
    ``DQ_LOW_CONFIDENCE``), never an exception."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_provider: LLMProvider | None = None,
        registry: AcordFormRegistry | None = None,
        maps: AcordMaps | None = None,
        models: ModelsConfig | None = None,
    ) -> None:
        s = settings or get_settings()
        reg = registry or AcordFormRegistry.from_yaml(s.config_dir / "acord" / "forms.yaml")
        maps = maps or AcordMaps.load(s.config_dir / "acord", reg)
        self._acro = AcroFormExtractor(s, registry=reg, maps=maps)
        self._llm: LlmFormExtractor | None = None
        if llm_provider is not None:
            self._llm = LlmFormExtractor(
                s, llm_provider=llm_provider, registry=reg, maps=maps, models=models
            )

    async def extract(
        self, pdf: bytes, *, form: AcordFormSpec, variant: PdfVariant, idempotency_key: str
    ) -> DocumentExtraction:
        kw: dict[str, Any] = {"form": form, "variant": variant, "idempotency_key": idempotency_key}
        if variant is PdfVariant.FILLABLE:
            return await self._acro.extract(pdf, **kw)
        if self._llm is None:
            return _empty(form, variant, ["no LLM bound for a non-fillable PDF"], [])
        try:
            return await self._llm.extract(pdf, **kw)
        except ExtractionFailedError as e:
            return _empty(form, variant, [f"vision path failed ({e})"], e.cost_entries)


def _empty(
    form: AcordFormSpec, variant: PdfVariant, errors: list[str], entries: list[CostEntry]
) -> DocumentExtraction:
    log.warning("ACORD %s (%s) %s: %s", form.form, form.edition, variant, "; ".join(errors))
    return DocumentExtraction(
        path=ExtractionPath.VISION_LLM,
        values={},
        provenance={},
        cost=CostSummary.of(entries),
        cost_entries=entries,
        errors=errors,
    )
