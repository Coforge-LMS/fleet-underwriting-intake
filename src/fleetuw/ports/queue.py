"""MessageQueue: the inbox queue the bucket notifies (SQS on AWS), read by the intake worker.

Delivery is at least once: a message received but not deleted becomes visible again when its
visibility timeout passes, and is delivered again (``receive_count`` grows). The queue moves a
message that keeps failing to its dead-letter queue; the worker never sees that.
"""

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field


class QueueMessage(BaseModel):
    """One delivery of a message. ``receipt`` names this delivery, for delete and extend."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    body: str
    receipt: str = Field(min_length=1)
    receive_count: int = Field(ge=1, description="Deliveries so far, this one included")


@runtime_checkable
class MessageQueue(Protocol):
    async def receive(self, *, max_messages: int = 1, wait_s: int = 20) -> list[QueueMessage]:
        """Up to ``max_messages``, waiting up to ``wait_s`` for one (long polling); [] if none.

        Each message returned is hidden from other receivers until deleted or timed out.
        """
        ...

    async def delete(self, message: QueueMessage) -> None:
        """Done with it: it is never delivered again."""
        ...

    async def extend(self, message: QueueMessage, seconds: int) -> None:
        """Keep it hidden for ``seconds`` from now (a run that takes longer than the timeout)."""
        ...
