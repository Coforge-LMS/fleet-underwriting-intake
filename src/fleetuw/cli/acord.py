"""``fleetuw acord``."""

from typing import Annotated

import typer

from fleetuw.cli.common import seed_config
from fleetuw.config.settings import Settings

acord_app = typer.Typer(help="ACORD form tools (ADR-006).", no_args_is_help=True)


@acord_app.command("inventory")
def acord_inventory(
    check: Annotated[
        bool, typer.Option("--check", help="Fail if a committed inventory is stale")
    ] = False,
) -> None:
    """Dump every AcroForm field of each blank to contracts/acord/{slug}_fields.json."""
    from fleetuw.documents.inventory import BlankCache, FieldInventory, build_inventory

    settings = Settings()
    cache = BlankCache(settings.acord_cache_dir)
    stale: list[str] = []
    for spec in seed_config(settings).registry.active():
        blank = cache.get(spec)
        if blank is None:
            typer.echo(
                f"error: no cached blank for ACORD {spec.form}; run `make fetch-acord`", err=True
            )
            raise typer.Exit(1)
        inv = build_inventory(spec, blank)
        path = settings.contracts_dir / "acord" / spec.inventory_file
        if check:
            if not path.is_file() or FieldInventory.load(path) != inv:
                stale.append(str(path))
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(inv.dump())
        typer.echo(f"wrote {path} ({inv.field_count} fields, {inv.page_count} pages)")
    if stale:
        typer.echo("stale inventories:\n  " + "\n  ".join(stale), err=True)
        raise typer.Exit(1)
    if check:
        typer.echo("inventories are up to date")
