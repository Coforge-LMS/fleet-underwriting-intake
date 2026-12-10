"""Ports: the interfaces the intake agent and its worker depend on.

Each port is a ``runtime_checkable`` Protocol. Adapters live in ``fleetuw.adapters`` and are
chosen per profile in ``fleetuw.config.wiring``. Every adapter of a port must pass that port's
contract suite in ``tests/contract/``.
"""

from fleetuw.ports.documents import DocumentExtractor, FormIdentifier
from fleetuw.ports.llm import LLMProvider
from fleetuw.ports.queue import MessageQueue
from fleetuw.ports.storage import ObjectStore

__all__ = ["DocumentExtractor", "FormIdentifier", "LLMProvider", "MessageQueue", "ObjectStore"]
