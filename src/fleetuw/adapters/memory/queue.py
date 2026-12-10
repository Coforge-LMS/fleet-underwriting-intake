"""``InMemoryQueue``: the MessageQueue port as SQS behaves, for tests (profile ``test``).

A received message is hidden for ``visibility_s`` unless deleted or extended. ``receive``
never waits: an empty queue returns [] at once. ``clock`` lets a test move time forward.
"""

import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass

from fleetuw.ports.queue import QueueMessage


@dataclass
class _Stored:
    body: str
    visible_at: float = 0.0
    count: int = 0
    receipt: str | None = None


class InMemoryQueue:
    def __init__(
        self, *, visibility_s: int = 900, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.visibility_s = visibility_s
        self._clock = clock
        self._messages: dict[str, _Stored] = {}
        self._ids = itertools.count(1)

    def send(self, body: str) -> str:
        """Put a message on the queue, as the bucket notification does. Returns its id."""
        mid = f"m-{next(self._ids)}"
        self._messages[mid] = _Stored(body=body)
        return mid

    async def receive(self, *, max_messages: int = 1, wait_s: int = 20) -> list[QueueMessage]:
        now = self._clock()
        out: list[QueueMessage] = []
        for mid, m in self._messages.items():
            if len(out) >= max_messages:
                break
            if m.visible_at > now:
                continue
            m.count += 1
            m.receipt = f"{mid}:{m.count}"
            m.visible_at = now + self.visibility_s
            out.append(QueueMessage(id=mid, body=m.body, receipt=m.receipt, receive_count=m.count))
        return out

    async def delete(self, message: QueueMessage) -> None:
        self._messages.pop(self._current(message), None)

    async def extend(self, message: QueueMessage, seconds: int) -> None:
        self._messages[self._current(message)].visible_at = self._clock() + seconds

    def _current(self, message: QueueMessage) -> str:
        """The message id, if ``message`` is its latest delivery (SQS refuses stale receipts)."""
        m = self._messages.get(message.id)
        if m is None or m.receipt != message.receipt:
            raise LookupError(f"stale or unknown receipt for message {message.id}")
        return message.id
