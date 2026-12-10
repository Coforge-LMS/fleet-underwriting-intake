"""Form identification across fillable, flattened and scanned variants (fake blanks)."""

import re

import pytest
from pydantic import BaseModel

from fleetuw.adapters.documents.form_identifier import AcordFormIdentifier, IdentifiedForm
from fleetuw.documents import acroform
from fleetuw.documents.identify import detect_variant, header_footer_png
from fleetuw.domain.acord import FormEdition
from fleetuw.ports import FormIdentifier
from fleetuw.ports.documents import IdentifyMethod, PdfVariant
from fleetuw.ports.llm import LlmRequest
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import ScriptedLLM, blocks, item_of
from tests.support.llm import QWEN
from tests.support.paths import CONFIG
from tests.support.personas import RIDGELINE

SETTINGS = make_settings(config_dir=CONFIG)
_FORM = re.compile(r"acord(\d+)")


def _expected(filename: str) -> FormEdition:
    form = _FORM.match(filename)
    assert form is not None
    spec = next(s for s in registry().active() if s.form == form.group(1))
    return FormEdition(form=spec.form, edition=spec.edition)


def _reader(request: LlmRequest, _out: type[BaseModel]) -> BaseModel:
    """A perfect classifier: reads the form from the item (``acord129_p1.pdf.identify``)."""
    ed = _expected(item_of(request))
    return IdentifiedForm(form=ed.form, edition=ed.edition)


def _variant(renderer: AcordRenderer, world: World, v: PdfVariant) -> dict[str, bytes]:
    return renderer.variant(world.by_id(RIDGELINE), v)


@pytest.mark.parametrize("variant", list(PdfVariant))
def test_variant_detection(fake_renderer: AcordRenderer, world: World, variant: PdfVariant) -> None:
    for pdf in _variant(fake_renderer, world, variant).values():
        assert detect_variant(acroform.facts(pdf)) is variant


@pytest.mark.slow
async def test_fillable_uses_the_acroform_identifier(
    fake_renderer: AcordRenderer, world: World
) -> None:
    llm = ScriptedLLM(_reader)
    ident = AcordFormIdentifier(SETTINGS, llm_provider=llm)
    assert isinstance(ident, FormIdentifier)
    docs = _variant(fake_renderer, world, PdfVariant.FILLABLE)
    assert {n.split("_")[0].removesuffix(".pdf") for n in docs} >= {
        "acord125",
        "acord127",
        "acord129",
    }
    for name, pdf in docs.items():
        result = await ident.identify(pdf, filename=name)
        assert result.edition == _expected(name)
        assert result.method is IdentifyMethod.ACROFORM_FIELD
        assert result.confidence == 1.0
        assert result.cost.total_usd == 0
    assert llm.requests == []  # zero tokens


async def test_flattened_uses_the_printed_footer(
    fake_renderer: AcordRenderer, world: World
) -> None:
    llm = ScriptedLLM(_reader)
    ident = AcordFormIdentifier(SETTINGS, llm_provider=llm)
    for name, pdf in _variant(fake_renderer, world, PdfVariant.FLATTENED).items():
        result = await ident.identify(pdf, filename=name)
        assert result.variant is PdfVariant.FLATTENED
        assert result.edition == _expected(name)
        assert result.method is IdentifyMethod.PRINTED_TEXT
    assert llm.requests == []


async def test_scanned_asks_the_classifier_with_two_crops(
    fake_renderer: AcordRenderer, world: World
) -> None:
    llm = ScriptedLLM(_reader)
    ident = AcordFormIdentifier(SETTINGS, llm_provider=llm)
    for name, pdf in _variant(fake_renderer, world, PdfVariant.SCANNED).items():
        result = await ident.identify(
            pdf, filename=name, idempotency_key=f"{RIDGELINE}:intake:{name}.identify"
        )
        assert result.variant is PdfVariant.SCANNED
        assert result.edition == _expected(name)
        assert result.method is IdentifyMethod.LLM
        assert result.confidence == 0.8
        assert len(result.cost_entries) == 1
        assert result.cost.llm_usd > 0
    req = llm.requests[0]
    assert req.model == QWEN
    assert req.tier == "classify"
    images = [b for b in blocks(req) if b["type"] == "image"]
    assert len(images) == 2
    assert "ACORD 129 (2009/11)" in (req.system or "")


@pytest.mark.parametrize(
    ("form", "edition"),
    [("129", "2009/11"), ("ACORD 129 (2009/11)", "2009/11"), ("129", "(2009/11)")],
)
async def test_classifier_answer_is_read_like_a_printed_footer(
    fake_renderer: AcordRenderer, world: World, form: str, edition: str
) -> None:
    # Live Qwen3-VL answered form="ACORD 125 (2016/03)" for every scan in the 2026-12-10 smoke run.
    llm = ScriptedLLM(lambda _r, _o: IdentifiedForm(form=form, edition=edition))
    pdf = _variant(fake_renderer, world, PdfVariant.SCANNED)["acord129_p1.pdf"]

    result = await AcordFormIdentifier(SETTINGS, llm_provider=llm).identify(pdf)

    assert result.edition == FormEdition(form="129", edition="2009/11")


async def test_classifier_answer_outside_the_registry_is_unknown(
    fake_renderer: AcordRenderer, world: World
) -> None:
    def wrong(_r: LlmRequest, _o: type[BaseModel]) -> BaseModel:
        return IdentifiedForm(form="0129", edition="2001/01")

    pdf = next(iter(_variant(fake_renderer, world, PdfVariant.SCANNED).values()))
    result = await AcordFormIdentifier(SETTINGS, llm_provider=ScriptedLLM(wrong)).identify(pdf)
    assert result.edition is None
    assert result.confidence == 0.0
    assert len(result.cost_entries) == 1  # the attempt still costs


async def test_a_text_pdf_without_acord_is_not_a_form(world: World) -> None:
    from datetime import date

    from fleetuw.seed.build import loss_runs

    llm = ScriptedLLM(_reader)
    ident = AcordFormIdentifier(SETTINGS, llm_provider=llm)
    for pdf in loss_runs(world.by_id("SUB-2026-0008"), date(2026, 12, 1)).values():
        result = await ident.identify(pdf)
        assert result.acord is False
        assert result.edition is None
    assert llm.requests == []


async def test_refusal_or_blank_answer_is_unknown(
    fake_renderer: AcordRenderer, world: World
) -> None:
    pdf = next(iter(_variant(fake_renderer, world, PdfVariant.SCANNED).values()))
    for answer, acord in ((None, True), (IdentifiedForm(form="", edition=""), False)):
        llm = ScriptedLLM(lambda _r, _o, a=answer: a)  # type: ignore[misc]
        result = await AcordFormIdentifier(SETTINGS, llm_provider=llm).identify(pdf)
        assert result.edition is None
        assert result.acord is acord  # a refusal is not evidence the scan is not ACORD


async def test_scanned_without_an_llm_is_unknown(
    fake_renderer: AcordRenderer, world: World
) -> None:
    pdf = next(iter(_variant(fake_renderer, world, PdfVariant.SCANNED).values()))
    result = await AcordFormIdentifier(SETTINGS).identify(pdf)
    assert result.edition is None
    assert result.method is None


async def test_key_defaults_to_a_content_hash(fake_renderer: AcordRenderer, world: World) -> None:
    llm = ScriptedLLM(lambda _r, _o: IdentifiedForm(form="129", edition="2009/11"))
    pdf = next(iter(_variant(fake_renderer, world, PdfVariant.SCANNED).values()))
    await AcordFormIdentifier(SETTINGS, llm_provider=llm).identify(pdf)
    assert llm.requests[0].idempotency_key.startswith("adhoc:identify:")


def test_crops_are_small_pngs(fake_renderer: AcordRenderer, world: World) -> None:
    pdf = next(iter(_variant(fake_renderer, world, PdfVariant.SCANNED).values()))
    header, footer = header_footer_png(pdf)
    assert header.startswith(b"\x89PNG")
    assert footer.startswith(b"\x89PNG")
    assert len(header) + len(footer) < 400_000
