"""Extraction eval: scoring, thresholds, report, and the live LLM stack."""

from decimal import Decimal
from typing import Any

import pytest

from fleetuw.adapters.documents.extractors import VariantDispatchExtractor
from fleetuw.adapters.documents.form_identifier import AcordFormIdentifier
from fleetuw.adapters.llm.decorators import BudgetLLM
from fleetuw.documents.package import AcordMaps
from fleetuw.evals.extraction import (
    DEFAULT_CASES,
    THRESHOLDS,
    DocResult,
    evaluate,
    report_markdown,
    stage_for,
    summarise,
    with_fillable,
)
from fleetuw.evals.runner import llm_stack
from fleetuw.ports.documents import PdfVariant
from fleetuw.ports.llm import LLMProvider
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import acord_answers, scripted_reader
from tests.support.paths import CONFIG

SETTINGS = make_settings(config_dir=CONFIG, models_file=CONFIG / "models.yaml")


@pytest.fixture(scope="module")
def answers(world: World, maps: AcordMaps, fake_renderer: AcordRenderer) -> dict[Any, Any]:
    return acord_answers(world, maps, fake_renderer, {sid for sid, _ in DEFAULT_CASES})


async def _evaluate(
    llm: LLMProvider,
    cases: list[tuple[str, PdfVariant]],
    world: World,
    maps: AcordMaps,
    renderer: AcordRenderer,
) -> tuple[list[DocResult], bool]:
    return await evaluate(
        cases,
        world=world,
        renderer=renderer,
        registry=registry(),
        maps=maps,
        identifier=AcordFormIdentifier(SETTINGS, llm_provider=llm),
        extractor=VariantDispatchExtractor(SETTINGS, llm_provider=llm),
    )


def test_cases_and_stages(world: World) -> None:
    cases = with_fillable(DEFAULT_CASES)
    assert cases[0] == ("SUB-2026-0001", PdfVariant.FILLABLE)
    assert len([c for c in cases if c[1] is PdfVariant.FILLABLE]) == 4
    summit = world.by_id("SUB-2026-0002")  # inbox: flattened
    assert stage_for(summit, PdfVariant.FLATTENED) == "intake"
    assert stage_for(summit, PdfVariant.SCANNED) == "eval-scanned"


@pytest.mark.slow
async def test_a_perfect_reader_scores_100_everywhere(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, answers: dict[Any, Any]
) -> None:
    llm = scripted_reader(answers)
    cases = with_fillable(
        [("SUB-2026-0001", PdfVariant.FLATTENED), ("SUB-2026-0001", PdfVariant.SCANNED)]
    )
    results, stopped = await _evaluate(llm, cases, world, maps, fake_renderer)
    assert not stopped
    summary = {s.variant: s for s in summarise(results)}
    assert set(summary) == set(PdfVariant)
    for s in summary.values():
        assert s.accuracy == 1.0
        assert s.key_exact == s.key_total > 0 or s.variant is PdfVariant.FILLABLE
        assert s.passed
    assert summary[PdfVariant.FILLABLE].usd == 0
    assert summary[PdfVariant.SCANNED].usd > 0
    keys = {r.idempotency_key for r in llm.requests}
    assert "SUB-2026-0001:eval-scanned:acord129_p1.pdf.identify" in keys
    assert "SUB-2026-0001:eval-flattened:acord129_p1.pdf.extract" in keys


async def test_one_vin_typo_fails_the_key_field_gate(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, answers: dict[Any, Any]
) -> None:
    llm = scripted_reader(answers, vin_typo=True)
    results, _ = await _evaluate(
        llm, [("SUB-2026-0001", PdfVariant.SCANNED)], world, maps, fake_renderer
    )
    (s,) = summarise(results)
    assert s.accuracy > THRESHOLDS[PdfVariant.SCANNED]  # the fields are fine overall…
    assert s.key_exact == s.key_total - 3  # …but one VIN per 129 page is wrong
    assert not s.passed
    report = report_markdown(results)
    assert "**FAIL**" in report
    assert "## Misses" in report
    assert "vehicles[0].vin" in report


def test_live_stack_is_the_bound_llm_behind_a_spend_cap() -> None:
    llm = llm_stack(SETTINGS, max_usd=Decimal(1))
    chain = []
    node: object | None = llm
    while node is not None:
        chain.append(type(node).__name__)
        node = getattr(node, "inner", None)
    assert chain == ["BudgetLLM", "TracedLLM", "MeteredLLM", "PiiRedactingLLM", "ClaudeLLM"]


async def test_the_spend_cap_keeps_the_documents_already_scored(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, answers: dict[Any, Any]
) -> None:
    llm = BudgetLLM(scripted_reader(answers), budget_usd=Decimal("0.000001"))
    cases = with_fillable([("SUB-2026-0001", PdfVariant.SCANNED)])
    results, stopped = await _evaluate(llm, cases, world, maps, fake_renderer)
    assert stopped
    assert results  # the fillable documents, scored before the first paid call
    assert {r.variant for r in results} == {PdfVariant.FILLABLE}


def test_the_test_profile_has_no_llm_to_evaluate() -> None:
    with pytest.raises(ValueError, match="binds no LLM"):
        llm_stack(make_settings(adapters_profile="test"), max_usd=Decimal(1))
