"""In-memory adapters: hermetic fakes for unit tests (profile ``test``)."""

from fleetuw.adapters.memory.queue import InMemoryQueue
from fleetuw.adapters.memory.storage import InMemoryObjectStore

__all__ = ["InMemoryObjectStore", "InMemoryQueue"]
