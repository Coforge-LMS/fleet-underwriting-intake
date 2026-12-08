"""API: the MinIO inbox webhook that runs intake (``api/inbox.py``), plus logs and traces."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from fleetuw import __version__
from fleetuw.api.deps import Deps
from fleetuw.api.inbox import inbox_router
from fleetuw.config.container import Container
from fleetuw.config.settings import Settings, get_settings
from fleetuw.observability.logs import configure as configure_logging
from fleetuw.observability.setup import configure_telemetry, instrument_fastapi


def create_app(settings: Settings | None = None, *, container: Container | None = None) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)
    telemetry = configure_telemetry(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            telemetry.shutdown()

    app = FastAPI(title="Fleet Underwriting Intake API", version=__version__, lifespan=lifespan)
    instrument_fastapi(app)
    app.include_router(inbox_router(Deps(cfg, container=container)))

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "api", "version": __version__}

    return app


app = create_app()
