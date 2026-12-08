"""What the routes use, built from the Container on first use (``/healthz`` needs none)."""

from fleetuw.agents import intake
from fleetuw.agents.intake import IntakeAgent
from fleetuw.config.container import Container
from fleetuw.config.settings import Settings
from fleetuw.ports import ObjectStore


class Deps:
    def __init__(self, settings: Settings, *, container: Container | None = None) -> None:
        self.settings = settings
        self._container = container
        self._intake: IntakeAgent | None = None

    @property
    def container(self) -> Container:
        if self._container is None:
            self._container = Container.from_settings(self.settings)
        return self._container

    @property
    def store(self) -> ObjectStore:
        return self.container.object_store

    @property
    def intake(self) -> IntakeAgent:
        if self._intake is None:
            self._intake = self.container.inject(intake.build)
        return self._intake
