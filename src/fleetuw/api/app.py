"""API: the MinIO inbox webhook that runs intake (``api/inbox.py``), plus logs and traces."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from fleetuw import __version__
from fleetuw.api.deps import Deps
from fleetuw.api.inbox import inbox_router, resume_unfinished
from fleetuw.config.settings import Settings, get_settings
from fleetuw.config.wiring import Adapters
from fleetuw.observability.logs import configure as configure_logging
from fleetuw.observability.setup import configure_telemetry, instrument_fastapi

log = logging.getLogger("fleetuw.api")


def create_app(settings: Settings | None = None, *, adapters: Adapters | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)
    telemetry = configure_telemetry(cfg)
    deps = Deps(cfg, adapters=adapters)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        resumed: list[asyncio.Task[None]] = []
        try:
            resumed = await resume_unfinished(deps)
        except Exception:  # MinIO not reachable yet: serve anyway, new events still arrive
            log.exception("could not check the inbox for unfinished runs")
        try:
            yield
        finally:
            for task in resumed:  # cut short again: the next start resumes them
                task.cancel()
            await asyncio.gather(*resumed, return_exceptions=True)
            telemetry.shutdown()

    app = FastAPI(title="Fleet Underwriting Intake API", version=__version__, lifespan=lifespan)
    instrument_fastapi(app)
    app.include_router(inbox_router(deps))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "api", "version": __version__}

    return app


app = create_app()
