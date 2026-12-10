"""What the routes use, built on first use (``/healthz`` needs none)."""

from fleetuw.agents import intake
from fleetuw.agents.intake import IntakeAgent
from fleetuw.config import wiring
from fleetuw.config.settings import Settings
from fleetuw.ports import ObjectStore


class Deps:
    def __init__(self, settings: Settings, *, adapters: wiring.Adapters | None = None) -> None:
        self.settings = settings
        self._adapters = adapters
        self._intake: IntakeAgent | None = None

    @property
    def adapters(self) -> wiring.Adapters:
        if self._adapters is None:
            self._adapters = wiring.build(self.settings)
        return self._adapters

    @property
    def store(self) -> ObjectStore:
        return self.adapters.object_store

    @property
    def intake(self) -> IntakeAgent:
        if self._intake is None:
            a = self.adapters
            self._intake = intake.IntakeAgent(
                object_store=a.object_store,
                form_identifier=a.form_identifier,
                document_extractor=a.document_extractor,
                registry=a.registry,
                maps=a.maps,
            )
        return self._intake
