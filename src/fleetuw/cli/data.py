"""Top-level commands: ACORD blanks."""

import typer

from fleetuw.cli.common import seed_config
from fleetuw.config.settings import Settings

data_app = typer.Typer()


@data_app.command("fetch-acord")
def fetch_acord() -> None:
    """Download licensed ACORD blanks (sha256-verified) into the local cache (ADR-006)."""
    from fleetuw.documents.inventory import BlankCache, BlankMismatchError
    from fleetuw.seed.runner import AcordSources
    from fleetuw.seed.runner import fetch_acord as run

    settings = Settings()
    sources = AcordSources.from_yaml(settings.config_dir / "acord" / "sources.yaml")
    try:
        run(sources, seed_config(settings).registry, BlankCache(settings.acord_cache_dir),
            log=typer.echo)  # fmt: skip
    except BlankMismatchError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
