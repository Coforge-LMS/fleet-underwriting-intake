"""`fleetuw` command line: the entrypoint of the `tools` image's one-shot jobs.

One module per command group. Commands import what they run lazily, so `fleetuw --help` is fast.
"""

import typer

from fleetuw import __version__
from fleetuw.cli.acord import acord_app
from fleetuw.cli.data import data_app
from fleetuw.cli.evals import extraction_app
from fleetuw.cli.inbox import inbox_app
from fleetuw.cli.intake import intake_app

app = typer.Typer(help="Fleet Underwriting intake tools.", no_args_is_help=True)


@app.command()
def version() -> None:
    """Print the package version."""
    typer.echo(__version__)


app.add_typer(data_app)  # no name: top-level commands
app.add_typer(acord_app, name="acord")
app.add_typer(inbox_app, name="inbox")
app.add_typer(intake_app, name="intake")
app.add_typer(extraction_app, name="extraction")
