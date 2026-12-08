"""Adapters used only by the container tests (port injection and decorators).

They subclass in-memory or scripted adapters so they satisfy the runtime-checkable port
Protocols (Python 3.12 checks Protocol members statically, so ``__getattr__`` delegation would not).
"""

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.config.settings import Settings
from fleetuw.ports import LLMProvider, ObjectStore
from tests.support.fake_llm import ScriptedLLM


class TaggedStore(InMemoryObjectStore):
    """A decorator: wraps the bound object store and records the wrap order."""

    def __init__(self, inner: ObjectStore, tag: str) -> None:
        super().__init__()
        self.inner = inner
        self.tag = tag


class LlmNeedingStore(ScriptedLLM):
    """An adapter that depends on another port, by parameter name."""

    def __init__(self, object_store: ObjectStore) -> None:
        super().__init__(lambda _request, _output: None)
        self.object_store = object_store


class StoreNeedingLlm(InMemoryObjectStore):
    def __init__(self, llm_provider: LLMProvider) -> None:
        super().__init__()
        self.llm_provider = llm_provider


class OptionalLlmStore(InMemoryObjectStore):
    """A port parameter with a default is injected only when that port is bound."""

    def __init__(self, llm_provider: LLMProvider | None = None) -> None:
        super().__init__()
        self.llm_provider = llm_provider


class SettingsStore(InMemoryObjectStore):
    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self.settings = settings


class NotAStore:
    """A decorator (or adapter) that forgets to implement the port it is bound to."""

    def __init__(self, inner: object = None) -> None:
        self.inner = inner
