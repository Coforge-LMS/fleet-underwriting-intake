"""``fleetuw extraction eval``: score live Claude extraction against ground truth."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer

from fleetuw.config.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Callable

    from fleetuw.domain.acord import AcordFormSpec
    from fleetuw.ports.documents import PdfVariant


extraction_app = typer.Typer(help="Document extraction evaluation.", no_args_is_help=True)


CaseOption = Annotated[
    list[str] | None,
    typer.Option(
        "--case", help="SID:variant (repeatable), e.g. SUB-2026-0001:scanned; default: the set"
    ),
]


def _cases(raw: list[str] | None) -> list[tuple[str, "PdfVariant"]]:
    from fleetuw.evals.extraction import DEFAULT_CASES, with_fillable
    from fleetuw.ports.documents import PdfVariant

    if not raw:
        return with_fillable(DEFAULT_CASES)
    out = []
    for item in raw:
        sid, _, variant = item.partition(":")
        out.append((sid, PdfVariant(variant or "fillable")))
    return with_fillable(out)


def _real_blanks(settings: Settings) -> "Callable[[AcordFormSpec], bytes]":
    from fleetuw.documents.inventory import BlankCache

    cache = BlankCache(settings.acord_cache_dir)

    def blanks(spec: "AcordFormSpec") -> bytes:
        data = cache.get(spec)
        if data is None:
            typer.echo(f"error: no cached blank for ACORD {spec.form}; run `make fetch-acord`",
                       err=True)  # fmt: skip
            raise typer.Exit(1)
        return data

    return blanks


@extraction_app.command("eval")
def extraction_eval(
    case: CaseOption = None,
    max_usd: Annotated[float | None, typer.Option(help="Spend cap (MAX_EVAL_USD)")] = None,
    report: Annotated[Path | None, typer.Option(help="Markdown report path")] = Path(
        "docs/extraction-accuracy.md"
    ),
    check: Annotated[bool, typer.Option("--check", help="Exit 1 below a threshold")] = False,
) -> None:
    """Score live Claude extraction on the licensed blanks (`make extraction-eval`)."""
    from decimal import Decimal

    from fleetuw.adapters.llm.decorators import BudgetExceededError
    from fleetuw.evals.extraction import report_markdown, summarise
    from fleetuw.evals.runner import run_extraction_eval

    settings = Settings()
    budget = Decimal(str(max_usd)) if max_usd is not None else settings.max_eval_usd
    typer.echo(f"live Claude ({settings.llm_backend}), spend capped at ${budget}")
    try:
        run = asyncio.run(
            run_extraction_eval(
                settings, _cases(case), blanks=_real_blanks(settings), max_usd=budget
            )
        )
    except BudgetExceededError as e:
        typer.echo(f"stopped: {e}", err=True)
        raise typer.Exit(2) from e
    for s in summarise(run.results):
        typer.echo(
            f"{s.variant.value:>9}: {s.accuracy:.2%} over {s.expected} fields "
            f"(threshold {s.threshold:.0%}), key fields {s.key_exact}/{s.key_total}, "
            f"${s.usd:.4f} {'pass' if s.passed else 'FAIL'}"
        )
    typer.echo(f"spent ${run.spent_usd:.4f} of ${budget}")
    if report is not None:
        notes = [f"Live spend for this run: ${run.spent_usd:.4f}."]
        report.write_text(report_markdown(run.results, notes=notes))
        typer.echo(f"wrote {report}")
    if check and not all(s.passed for s in summarise(run.results)):
        raise typer.Exit(1)
