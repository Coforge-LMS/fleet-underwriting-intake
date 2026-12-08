"""In-memory adapters (profile ``test``) against the port contract suites."""

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.ports import ObjectStore
from tests.contract.suites import ObjectStoreContract


class TestInMemoryObjectStore(ObjectStoreContract):
    @pytest.fixture
    def store(self) -> ObjectStore:
        return InMemoryObjectStore()
