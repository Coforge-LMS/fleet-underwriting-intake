"""Ports: the interfaces the intake agent depends on.

Each port is a ``runtime_checkable`` Protocol. Adapters live in ``fleetuw.adapters`` and are
bound per profile in ``config/adapters.yaml`` by the DI container
(``fleetuw.config.container``). Every adapter of a port must pass that port's contract suite
in ``tests/contract/``.
"""

from fleetuw.ports.documents import DocumentExtractor, FormIdentifier
from fleetuw.ports.llm import LLMProvider
from fleetuw.ports.storage import ObjectStore

__all__ = ["DocumentExtractor", "FormIdentifier", "LLMProvider", "ObjectStore"]
