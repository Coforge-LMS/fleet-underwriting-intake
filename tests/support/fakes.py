"""One container wired with in-memory adapters, and a handle to its store.

Tests assert through the store's port methods; nothing here reaches into a fake.
"""

from dataclasses import dataclass

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.config.container import AdaptersConfig, Container
from fleetuw.config.settings import Settings
from tests.support.factories import make_settings
from tests.support.paths import CONFIG


@dataclass
class Fakes:
    container: Container
    store: InMemoryObjectStore


def container_with_fakes(settings: Settings | None = None) -> Fakes:
    """The ``test`` profile of ``config/adapters.yaml`` with an object store the test holds."""
    container = Container(
        AdaptersConfig.from_yaml(CONFIG / "adapters.yaml"),
        "test",
        settings=settings or make_settings(adapters_profile="test"),
    )
    store = InMemoryObjectStore()
    container.override("object_store", store)
    return Fakes(container=container, store=store)


def cli_object_store(monkeypatch: pytest.MonkeyPatch) -> InMemoryObjectStore:
    """The object store every CLI command in this test shares."""
    container = Container.from_settings(make_settings())
    store = InMemoryObjectStore()
    container.override("object_store", store)
    monkeypatch.setattr(Container, "from_settings", lambda _settings: container)
    return store
