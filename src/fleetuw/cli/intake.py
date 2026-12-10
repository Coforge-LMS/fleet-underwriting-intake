"""``fleetuw intake``: run intake from the command line (the Fargate task's entrypoint on AWS).

- ``run SID``: run one submission straight from the inbox, no queue. Exit 0 done, 1 intake
  failed (the report is written), 2 manifest missing or invalid, 3 unexpected error (no report).
"""

import asyncio
from typing import TYPE_CHECKING, Annotated

import typer

from fleetuw.config.settings import Settings

if TYPE_CHECKING:
    from fleetuw.agents.intake import IntakeAgent
    from fleetuw.config.wiring import Adapters

intake_app = typer.Typer(help="Run intake (the AWS task's entrypoint).", no_args_is_help=True)


def _agent(a: "Adapters") -> "IntakeAgent":
    from fleetuw.agents import intake

    return intake.IntakeAgent(
        object_store=a.object_store,
        form_identifier=a.form_identifier,
        document_extractor=a.document_extractor,
        registry=a.registry,
        maps=a.maps,
    )


def _logging(settings: Settings) -> None:
    from fleetuw.observability import logs

    logs.configure(settings.log_level)


@intake_app.command("run")
def intake_run(submission_id: Annotated[str, typer.Argument(help="e.g. SUB-2026-0002")]) -> None:
    """Run intake once on submissions-inbox/<SID>/manifest.json, then exit."""
    from pydantic import ValidationError

    from fleetuw.agents.intake import IntakeFailedError, artifacts_base, intake_input
    from fleetuw.config import wiring
    from fleetuw.ports.storage import ObjectNotFoundError

    settings = Settings()
    _logging(settings)
    adapters = wiring.build(settings)
    agent = _agent(adapters)
    key = f"{submission_id}/manifest.json"

    async def run() -> None:
        try:
            inp = await intake_input(adapters.object_store, key)
        except (ObjectNotFoundError, ValidationError) as e:
            typer.echo(f"error: manifest {key} is missing or invalid: {e}", err=True)
            raise typer.Exit(2) from e
        except Exception as e:
            # Without s3:ListBucket, S3 answers a HEAD on a missing key with 403, not 404.
            typer.echo(
                f"error: cannot read manifest {key}: {e} "
                "(if the key may be missing, the role needs s3:ListBucket on the inbox bucket)",
                err=True,
            )
            raise typer.Exit(3) from e
        base = artifacts_base(inp.submission_id, inp.run_id)
        typer.echo(f"intake {inp.submission_id}/{inp.run_id} started")
        try:
            result = await agent.run(inp)
        except IntakeFailedError as e:
            typer.echo(f"intake failed: {e}", err=True)
            raise typer.Exit(1) from e
        except Exception as e:
            typer.echo(f"error: intake crashed, no report written: {e}", err=True)
            raise typer.Exit(3) from e
        flags = ",".join(f.value for f in result.dq_flags) or "none"
        typer.echo(
            f"done: {result.vehicle_count} vehicles, {result.driver_count} drivers, "
            f"flags {flags}, ${result.cost.total_usd}"
        )
        typer.echo(f"extract: {result.extract_ref.key}")
        typer.echo(f"report:  {base}.report.json")

    asyncio.run(run())
