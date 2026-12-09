"""Wire an extraction eval: blanks → renders, live Claude behind a spend cap, the adapters.

Claude is the profile's ``llm_provider`` (``local``: Foundry by default, ADR-009), wrapped in
``BudgetLLM``, which refuses any call once the metered spend reaches ``max_usd``.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from fleetuw.adapters.llm.decorators import BudgetLLM
from fleetuw.config import wiring
from fleetuw.config.settings import Settings
from fleetuw.domain.acord import AcordFormSpec
from fleetuw.evals.extraction import DocResult, evaluate
from fleetuw.ports.documents import PdfVariant
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.runner import SeedConfig


@dataclass
class EvalRun:
    results: list[DocResult]
    spent_usd: Decimal
    stopped: bool = False  # the spend cap ended the run before every case was scored


def llm_stack(settings: Settings, *, max_usd: Decimal) -> BudgetLLM:
    llm = wiring.llm_provider(settings)
    if llm is None:
        raise ValueError(f"ADAPTERS_PROFILE={settings.adapters_profile} binds no LLM")
    return BudgetLLM(llm, budget_usd=max_usd)


async def run_extraction_eval(
    settings: Settings,
    cases: Sequence[tuple[str, PdfVariant]],
    *,
    blanks: Callable[[AcordFormSpec], bytes],
    max_usd: Decimal | None = None,
) -> EvalRun:
    cfg = SeedConfig(settings.config_dir)
    world = cfg.world()
    renderer = AcordRenderer(cfg.maps, cfg.registry, blanks, seed=world.scenarios.seed)
    llm = llm_stack(settings, max_usd=max_usd if max_usd is not None else settings.max_eval_usd)
    adapters = wiring.build(settings, llm=llm)
    results, stopped = await evaluate(
        cases,
        world=world,
        renderer=renderer,
        registry=cfg.registry,
        maps=cfg.maps,
        identifier=adapters.form_identifier,
        extractor=adapters.document_extractor,
    )
    return EvalRun(results=results, spent_usd=llm.spent_usd, stopped=stopped)
