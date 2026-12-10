"""``AcordFormIdentifier``: which ACORD form and edition is this PDF, and which variant?

Cheapest method first:
1. the AcroForm ``Form_EditionIdentifier_A`` value (fillable PDFs; confidence 1.0);
2. a printed ``ACORD nnn (YYYY/MM)`` footer in the text layer (flattened; 0.95);
3. The LLM (``classify`` tier) on the page-1 header and footer crops (scans; 0.8).

The result's ``edition`` is ``None`` when nothing matches a registered edition; the intake
agent then raises ``DQ_UNKNOWN_FORM_EDITION``.
"""

import hashlib
import logging

from pydantic import BaseModel, ConfigDict, Field

from fleetuw.config.settings import Settings, get_settings
from fleetuw.contracts.cost import CostSummary
from fleetuw.documents import acroform
from fleetuw.documents.identify import (
    detect_variant,
    from_acroform,
    from_printed_text,
    header_footer_png,
    mentions_acord,
    png_block,
)
from fleetuw.domain.acord import (
    AcordFormRegistry,
    AcordFormSpec,
    FormEdition,
    parse_printed_editions,
)
from fleetuw.llm.models import ModelsConfig
from fleetuw.llm.prompts import load_prompt
from fleetuw.ports.documents import FormIdentification, IdentifyMethod, PdfVariant
from fleetuw.ports.llm import LLMProvider, LlmRequest

log = logging.getLogger(__name__)

CONFIDENCE = {
    IdentifyMethod.ACROFORM_FIELD: 1.0,
    IdentifyMethod.PRINTED_TEXT: 0.95,
    IdentifyMethod.LLM: 0.8,
}


class IdentifiedForm(BaseModel):
    """What the classifier read from the crops."""

    model_config = ConfigDict(extra="forbid")

    form: str = Field(description="ACORD form number as printed, e.g. '129'; '' if not ACORD")
    edition: str = Field(description="Edition date as printed, YYYY/MM, e.g. '2009/11'; ''")


class AcordFormIdentifier:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        llm_provider: LLMProvider | None = None,
        registry: AcordFormRegistry | None = None,
        models: ModelsConfig | None = None,
    ) -> None:
        s = settings or get_settings()
        self._registry = registry or AcordFormRegistry.from_yaml(
            s.config_dir / "acord" / "forms.yaml"
        )
        self._llm = llm_provider
        self._models = models or ModelsConfig.from_yaml(s.models_path)
        forms = "\n".join(
            f"- ACORD {f.form} ({f.edition}): {f.title}" for f in self._registry.active()
        )
        self._system = load_prompt(s, "classify").format(forms=forms)
        self._ask = load_prompt(s, "classify.user")

    async def identify(
        self, pdf: bytes, *, filename: str | None = None, idempotency_key: str | None = None
    ) -> FormIdentification:
        found = await acroform.on_pdf_thread(acroform.facts, pdf)
        variant = detect_variant(found)
        pages = len(found.text)
        if variant is PdfVariant.FILLABLE and (spec := from_acroform(found, self._registry)):
            return self._result(spec, variant, IdentifyMethod.ACROFORM_FIELD, pages)
        if variant is not PdfVariant.SCANNED:
            if spec := from_printed_text(found, self._registry):
                return self._result(spec, variant, IdentifyMethod.PRINTED_TEXT, pages)
            if not mentions_acord(found):  # a loss run, a letter: not ours to extract
                return FormIdentification(
                    edition=None, acord=False, variant=variant,
                    method=IdentifyMethod.PRINTED_TEXT, page_count=pages,
                    confidence=CONFIDENCE[IdentifyMethod.PRINTED_TEXT],
                )  # fmt: skip
        if self._llm is None:
            log.warning("cannot identify %s: no text marker and no LLM bound", filename)
            return FormIdentification(edition=None, variant=variant, method=None,
                                      page_count=pages, confidence=0.0)  # fmt: skip
        return await self._ask_llm(pdf, variant, pages, filename, idempotency_key)

    async def _ask_llm(
        self,
        pdf: bytes,
        variant: PdfVariant,
        pages: int,
        filename: str | None,
        idempotency_key: str | None,
    ) -> FormIdentification:
        assert self._llm is not None  # noqa: S101 - checked by the caller
        tier = self._models.tier("classify")
        key = idempotency_key or f"adhoc:identify:{hashlib.sha256(pdf).hexdigest()[:16]}"
        images = [png_block(png) for png in await acroform.on_pdf_thread(header_footer_png, pdf)]
        request = LlmRequest(
            model=tier.model,
            system=self._system,
            messages=[
                {
                    "role": "user",
                    "content": [
                        *images,
                        {"type": "text", "text": self._ask},
                    ],
                }
            ],
            max_tokens=tier.max_tokens,
            tier="classify",
            idempotency_key=key,
        )
        result = await self._llm.parse(request, IdentifiedForm)
        entries = [result.cost] if result.cost is not None else []
        spec: AcordFormSpec | None = None
        not_acord = result.value is not None and not result.value.form.strip()
        if (v := result.value) is not None and v.form:
            # Qwen3-VL may put the whole footer in `form` ("ACORD 125 (2016/03)", not "125"):
            # reading the answer as a printed footer accepts either shape.
            read = parse_printed_editions(f"ACORD {v.form} ({v.edition.strip('() ')})")
            try:
                spec = self._registry.get(read[0].form.lstrip("0") or "0", read[0].edition)
            except (IndexError, KeyError):  # no footer in the answer, or not a registered one
                log.warning("%s: classifier read %r (%r), not registered",
                            filename, v.form, v.edition)  # fmt: skip
        return FormIdentification(
            edition=None if spec is None else _edition(spec),
            acord=not not_acord,
            variant=variant,
            method=IdentifyMethod.LLM,
            page_count=pages,
            confidence=CONFIDENCE[IdentifyMethod.LLM] if spec else 0.0,
            cost=CostSummary.of(entries),
            cost_entries=entries,
        )

    @staticmethod
    def _result(
        spec: AcordFormSpec, variant: PdfVariant, method: IdentifyMethod, pages: int
    ) -> FormIdentification:
        return FormIdentification(
            edition=_edition(spec),
            variant=variant,
            method=method,
            page_count=pages,
            confidence=CONFIDENCE[method],
        )


def _edition(spec: AcordFormSpec) -> FormEdition:
    return FormEdition(form=spec.form, edition=spec.edition)
