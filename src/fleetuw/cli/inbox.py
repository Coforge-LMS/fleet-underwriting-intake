"""``fleetuw inbox``."""

import asyncio
from typing import Annotated

import typer

from fleetuw.cli.common import object_store, seed_config
from fleetuw.config.settings import Settings

inbox_app = typer.Typer(help="Submission inbox tools.", no_args_is_help=True)


@inbox_app.command("drop")
def inbox_drop(submission_id: Annotated[str, typer.Argument(help="e.g. SUB-2026-0001")]) -> None:
    """Render a generated package into submissions-inbox (the manifest, last, starts intake)."""
    from fleetuw.documents.inventory import BlankCache
    from fleetuw.seed.runner import blank_source
    from fleetuw.seed.runner import inbox_drop as run

    settings = Settings()
    cfg = seed_config(settings)
    try:
        blanks = blank_source(cfg.registry, BlankCache(settings.acord_cache_dir))
        keys = asyncio.run(run(cfg, object_store(settings), blanks, submission_id))
    except (LookupError, FileNotFoundError) as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    for k, written in keys:
        typer.echo(f"{'put' if written else 'unchanged'} {k}")
    if not keys[-1][1]:
        typer.echo(
            f"manifest unchanged, so MinIO sends no event and intake does not run: delete "
            f"submissions-inbox/{submission_id}/ (MinIO console) and drop again"
        )
