"""Extractors and the variant dispatch, on fake-blank renders with a scripted reader."""

import base64
import json
from typing import Any

import pytest
from pydantic import BaseModel

from fleetuw.adapters.documents import extractors
from fleetuw.adapters.documents.extractors import (
    AcroFormExtractor,
    LlmFormExtractor,
    VariantDispatchExtractor,
)
from fleetuw.documents.extraction import flat_values, to_read_result, unverified_vins
from fleetuw.documents.fieldmap import read_values
from fleetuw.documents.identify import PAGE_TOKENS
from fleetuw.documents.package import AcordMaps
from fleetuw.documents.text import sorted_page_text
from fleetuw.domain.acord import AcordFormSpec
from fleetuw.domain.extract import ExtractionPath
from fleetuw.llm.models import ModelsConfig
from fleetuw.ports import DocumentExtractor
from fleetuw.ports.documents import ExtractionFailedError, PdfVariant
from fleetuw.ports.llm import LlmRequest
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import ScriptedLLM, acord_answers, blocks, perfect_reader
from tests.support.llm import QWEN
from tests.support.paths import CONFIG
from tests.support.personas import RIDGELINE

SETTINGS = make_settings(config_dir=CONFIG)
Docs = list[tuple[str, AcordFormSpec, bytes]]
#: A real misread from the local Qwen3-VL eval: the R of HHDR dropped (16 characters).
VIN = "3AKJHHDR6LS963991"
MISREAD = "3AKJHHD6LS963991"


@pytest.fixture(scope="module")
def answers(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> dict[tuple[str, str], tuple[Any, dict[str, Any]]]:
    return acord_answers(world, maps, fake_renderer, [RIDGELINE])


def _docs(renderer: AcordRenderer, world: World, variant: PdfVariant) -> Docs:
    sub = world.by_id(RIDGELINE)
    pdfs = renderer.variant(sub, variant)
    return [
        (d.planned.filename, registry().get(d.planned.form, d.planned.edition),
         pdfs[d.planned.filename])
        for d in renderer.fillable(sub)
    ]  # fmt: skip


def _key(filename: str) -> str:
    return f"{RIDGELINE}:intake:{filename}.extract"


def _truth(world: World) -> dict[str, Any]:
    return world.by_id(RIDGELINE).extract.flatten()


async def _check_against_truth(
    extractor: DocumentExtractor, docs: Docs, variant: PdfVariant, truth: dict[str, Any]
) -> list[Any]:
    out = []
    for name, spec, pdf in docs:
        got = await extractor.extract(pdf, form=spec, variant=variant, idempotency_key=_key(name))
        assert got.errors == [], name
        assert got.values, name
        wrong = {k: v for k, v in got.values.items() if truth.get(k) != v}
        assert wrong == {}, name
        assert set(got.provenance) == set(got.values)
        out.append(got)
    return out


# ── helpers ─────────────────────────────────────────────────────────────────────────────
def test_flat_values_round_trip(maps: AcordMaps, answers: dict[Any, Any]) -> None:
    for fmap, values in answers.values():
        read = read_values(fmap, values)
        flat = flat_values(read)
        back = to_read_result(flat, read.provenance, {g.path for g in fmap.groups})
        assert (back.data, back.items) == (read.data, read.items)


# ── VIN check ───────────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize(
    ("vin", "page_text", "unverified"),
    [
        (VIN, [f"1 2024 FREIGHTLINER {VIN} 80000"], []),  # printed as read
        (MISREAD, [f"1 2024 FREIGHTLINER {VIN} 80000"], ["vehicles[0].vin"]),  # not printed
        (VIN[:-1], [f"1 2024 FREIGHTLINER {VIN} 80000"], ["vehicles[0].vin"]),  # truncated
        (VIN.lower(), [f"1 2024 FREIGHTLINER {VIN} 80000"], []),  # case is not a misread
        (VIN, ["", " "], []),  # a scan: valid VIN
        (MISREAD, [""], ["vehicles[0].vin"]),  # a scan: 16 characters
        ("3AKJHHD R6LS963991", [""], []),  # a split VIN normalises to the valid one
        ("", [""], []),  # a blank VIN is a missing field, not a misread
    ],
)
def test_unverified_vins_flags_vins_the_page_does_not_confirm(
    vin: str, page_text: list[str], unverified: list[str]
) -> None:
    values = {"vehicles[0].vin": vin, "vehicles[0].make": "FREIGHTLINER"}

    assert unverified_vins(values, page_text) == unverified


# ── per path ────────────────────────────────────────────────────────────────────────────
@pytest.mark.slow
async def test_acroform_path_is_exact_and_free(fake_renderer: AcordRenderer, world: World) -> None:
    ex = AcroFormExtractor(SETTINGS)
    assert isinstance(ex, DocumentExtractor)
    got = await _check_against_truth(
        ex, _docs(fake_renderer, world, PdfVariant.FILLABLE), PdfVariant.FILLABLE, _truth(world)
    )
    vin = next(g.provenance["vehicles[0].vin"] for g in got if "vehicles[0].vin" in g.provenance)
    for g in got:
        assert g.path is ExtractionPath.ACROFORM
        assert g.cost.total_usd == 0
        assert {p.confidence for p in g.provenance.values()} == {1.0}
    assert (vin.document.form, vin.document.page) == ("129", 1)


@pytest.mark.parametrize("variant", [PdfVariant.FLATTENED, PdfVariant.SCANNED])
async def test_llm_path_decodes_page_images_through_the_map(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any], variant: PdfVariant
) -> None:
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm)
    got = await _check_against_truth(
        ex, _docs(fake_renderer, world, variant), variant, _truth(world)
    )
    for g in got:
        assert g.path is ExtractionPath.VISION_LLM
        assert {p.confidence for p in g.provenance.values()} == {0.8}
        assert len(g.cost_entries) == 1
    by_form = {r.idempotency_key.split(":")[2].split("_")[0].removesuffix(".pdf.extract"): r
               for r in llm.requests}  # fmt: skip
    for req in llm.requests:
        assert req.model == QWEN
        assert req.tier == "extract_vision"
        assert {b["type"] for b in blocks(req)} == {"image", "text"}
    assert by_form["acord127"].redact_pii is False  # drivers' DOB and licence are targets
    assert by_form["acord125"].redact_pii is True
    assert "ACORD 129" in (by_form["acord129"].system or "")


async def test_vision_sends_one_grayscale_png_per_page_and_no_pdf(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any]
) -> None:
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm)
    name, spec, pdf = next(d for d in _docs(fake_renderer, world, PdfVariant.SCANNED))

    await ex.extract(pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name))

    pngs = [base64.b64decode(b["source"]["data"]) for b in blocks(llm.requests[0])
            if b["type"] == "image"]  # fmt: skip
    # Byte 25 of a PNG is its IHDR colour type: 0 is grayscale.
    assert [png[25] for png in pngs] == [0] * len(sorted_page_text(pdf))


@pytest.mark.parametrize(
    ("variant", "dpi"), [(PdfVariant.FLATTENED, 200), (PdfVariant.SCANNED, 300)]
)
async def test_each_variant_renders_at_its_measured_dpi(
    fake_renderer: AcordRenderer,
    world: World,
    answers: dict[Any, Any],
    variant: PdfVariant,
    dpi: int,
) -> None:
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm)
    name, spec, pdf = next(d for d in _docs(fake_renderer, world, variant))

    await ex.extract(pdf, form=spec, variant=variant, idempotency_key=_key(name))

    png = next(base64.b64decode(b["source"]["data"]) for b in blocks(llm.requests[0])
               if b["type"] == "image")  # fmt: skip
    # Bytes 16-20 of a PNG are its IHDR width; ACORD pages are US letter, 8.5 inches wide.
    assert int.from_bytes(png[16:20]) == round(8.5 * dpi)


async def test_the_instruction_carries_the_answer_schema(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any]
) -> None:
    # Constrained decoding never shows the model the schema; the prompt must.
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm)
    docs = _docs(fake_renderer, world, PdfVariant.SCANNED)
    name, spec, pdf = next(d for d in docs if "129" in d[0])

    await ex.extract(pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name))

    schema = json.loads(blocks(llm.requests[0])[-1]["text"].split("JSON schema:\n", 1)[1])
    assert "vehicles" in schema["properties"]


def _never_render(*_args: Any, **_kwargs: Any) -> list[bytes]:
    raise AssertionError("a page was rendered before the context check")


async def test_vision_refuses_more_pages_than_the_context_holds(
    fake_renderer: AcordRenderer,
    world: World,
    answers: dict[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Ollama silently drops the start of an over-long prompt; fail the read instead.
    tiny = ModelsConfig.model_validate(
        {
            "tiers": {
                "extract_vision": {
                    "model": QWEN,
                    "max_tokens": 1000,
                    "context_window": 1000 + PAGE_TOKENS,
                }
            }
        }
    )
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm, models=tiny)
    name, spec, pdf = next(
        d for d in _docs(fake_renderer, world, PdfVariant.SCANNED)
        if len(sorted_page_text(d[2])) > 1
    )  # fmt: skip
    monkeypatch.setattr(extractors, "page_images", _never_render)  # refused before rendering
    with pytest.raises(ExtractionFailedError, match="context"):
        await ex.extract(pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name))
    assert llm.requests == []


def _capped(mb: float) -> ModelsConfig:
    return ModelsConfig.model_validate(
        {"tiers": {"extract_vision": {"model": QWEN, "max_tokens": 1000}}, "max_request_mb": mb}
    )


async def test_a_capped_request_sends_jpeg_pages_within_the_cap(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any]
) -> None:
    # Bedrock's Qwen3-VL rejects a request over about 4 MB; lossless scan pages are 3-4 MB each.
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm, models=_capped(1.0))
    name, spec, pdf = next(
        d for d in _docs(fake_renderer, world, PdfVariant.SCANNED) if "129" in d[0]
    )

    await ex.extract(pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name))

    images = [b["source"] for b in blocks(llm.requests[0]) if b["type"] == "image"]
    assert {i["media_type"] for i in images} == {"image/jpeg"}
    assert len(images) == len(sorted_page_text(pdf))
    assert sum(len(i["data"]) for i in images) <= 1_000_000


async def test_pages_that_cannot_fit_the_cap_fail_the_read_without_a_call(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any]
) -> None:
    llm = ScriptedLLM(perfect_reader(answers))
    ex = LlmFormExtractor(SETTINGS, llm_provider=llm, models=_capped(0.001))
    name, spec, pdf = next(d for d in _docs(fake_renderer, world, PdfVariant.SCANNED))

    with pytest.raises(ExtractionFailedError, match="request limit"):
        await ex.extract(pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name))
    assert llm.requests == []


def _misread_first_vin(answers: dict[Any, Any]) -> ScriptedLLM:
    perfect = perfect_reader(answers)

    def answer(req: LlmRequest, out: type[BaseModel]) -> BaseModel:
        data = perfect(req, out).model_dump()
        data["vehicles"][0]["vin"] = data["vehicles"][0]["vin"][:-1]  # 16 characters
        return out.model_validate(data)

    return ScriptedLLM(answer)


@pytest.mark.parametrize("variant", [PdfVariant.FLATTENED, PdfVariant.SCANNED])
async def test_a_vin_the_page_does_not_confirm_gets_zero_confidence(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any], variant: PdfVariant
) -> None:
    ex = LlmFormExtractor(SETTINGS, llm_provider=_misread_first_vin(answers))
    name, spec, pdf = next(d for d in _docs(fake_renderer, world, variant) if "129" in d[0])

    got = await ex.extract(pdf, form=spec, variant=variant, idempotency_key=_key(name))

    low = {k: p.confidence for k, p in got.provenance.items() if p.confidence < 0.8}
    assert (low, [e.split(" ")[0] for e in got.errors]) == (
        {"vehicles[0].vin": 0.0},
        ["vehicles[0].vin"],
    )


# ── dispatch ────────────────────────────────────────────────────────────────────────────
async def test_flattened_goes_straight_to_vision(
    fake_renderer: AcordRenderer, world: World, answers: dict[Any, Any]
) -> None:
    llm = ScriptedLLM(perfect_reader(answers))
    ex = VariantDispatchExtractor(SETTINGS, llm_provider=llm)
    assert isinstance(ex, DocumentExtractor)
    name, spec, pdf = _docs(fake_renderer, world, PdfVariant.FLATTENED)[0]

    got = await ex.extract(pdf, form=spec, variant=PdfVariant.FLATTENED, idempotency_key=_key(name))

    assert (got.path, [r.idempotency_key for r in llm.requests]) == (
        ExtractionPath.VISION_LLM,
        [_key(name)],
    )


async def test_scanned_vision_failure_is_partial_not_fatal(
    fake_renderer: AcordRenderer, world: World
) -> None:
    llm = ScriptedLLM(lambda _r, _o: None)
    name, spec, pdf = _docs(fake_renderer, world, PdfVariant.SCANNED)[0]
    got = await VariantDispatchExtractor(SETTINGS, llm_provider=llm).extract(
        pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name)
    )
    assert got.values == {}
    assert got.errors[0].startswith("vision path failed")
    assert len(got.cost_entries) == 1


@pytest.mark.slow
async def test_fillable_never_calls_the_llm(fake_renderer: AcordRenderer, world: World) -> None:
    llm = ScriptedLLM(lambda _r, _o: None)
    ex = VariantDispatchExtractor(SETTINGS, llm_provider=llm)
    for name, spec, pdf in _docs(fake_renderer, world, PdfVariant.FILLABLE):
        got = await ex.extract(
            pdf, form=spec, variant=PdfVariant.FILLABLE, idempotency_key=_key(name)
        )
        assert got.path is ExtractionPath.ACROFORM
    assert llm.requests == []


async def test_no_llm_bound_returns_an_error(fake_renderer: AcordRenderer, world: World) -> None:
    name, spec, pdf = _docs(fake_renderer, world, PdfVariant.SCANNED)[0]
    got = await VariantDispatchExtractor(SETTINGS).extract(
        pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=_key(name)
    )
    assert got.values == {}
    assert got.errors == ["no LLM bound for a non-fillable PDF"]
