"""The ``test`` profile's adapters around an in-memory store the test holds.

Tests assert through the store's port methods; nothing here reaches into a fake.
"""

from dataclasses import dataclass

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.config import wiring
from fleetuw.config.settings import Settings
from tests.support.factories import make_settings


@dataclass
class Fakes:
    adapters: wiring.Adapters
    store: InMemoryObjectStore


def adapters_with_fakes(settings: Settings | None = None) -> Fakes:
    store = InMemoryObjectStore()
    adapters = wiring.build(settings or make_settings(adapters_profile="test"), store=store)
    return Fakes(adapters=adapters, store=store)


def cli_object_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryObjectStore:
    """The object store every CLI command in this test shares."""
    store = InMemoryObjectStore()
    monkeypatch.setattr(wiring, "object_store", lambda _settings: store)
    return store
