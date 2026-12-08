"""Wire an extraction eval: blanks → renders, live Claude behind a spend cap, the adapters.

Claude is the ``llm_provider`` bound in the active adapter profile (``local``: Foundry by
default, ADR-009), wrapped in ``BudgetLLM``, which refuses any call once the metered spend
reaches ``max_usd``.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from fleetuw.adapters.llm.decorators import BudgetLLM
from fleetuw.config.container import Container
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


def llm_stack(container: Container, *, max_usd: Decimal) -> BudgetLLM:
    return BudgetLLM(container.llm_provider, budget_usd=max_usd)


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
    container = Container.from_settings(settings)
    llm = llm_stack(container, max_usd=max_usd if max_usd is not None else settings.max_eval_usd)
    container.override("llm_provider", llm)
    results = await evaluate(
        cases,
        world=world,
        renderer=renderer,
        registry=cfg.registry,
        maps=cfg.maps,
        identifier=container.form_identifier,
        extractor=container.document_extractor,
    )
    return EvalRun(results=results, spent_usd=llm.spent_usd)
