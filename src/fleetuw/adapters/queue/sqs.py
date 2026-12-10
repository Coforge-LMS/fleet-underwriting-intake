"""``SqsQueue``: the inbox queue on Amazon SQS, with boto3 (FLEETUW_ENV=aws).

- ``receive`` long-polls: one request waits up to ``wait_s`` (at most 20) for a message,
  instead of many empty requests. It asks for ``ApproximateReceiveCount`` so the worker can
  log a retry.
- ``delete`` and ``extend`` use the receipt handle of this delivery.
- Credentials come from boto3's chain (the ECS task role). From a private subnet the calls go
  through the SQS interface endpoint (``com.amazonaws.<region>.sqs``, private DNS on).

boto3 is synchronous; calls run in a worker thread so the event loop is never blocked.
"""

import asyncio
from typing import Any

import boto3

from fleetuw.config.settings import Settings
from fleetuw.ports.queue import QueueMessage

MAX_WAIT_S = 20  # SQS's limit for one long poll
MAX_BATCH = 10  # SQS's limit for one receive


class SqsQueue:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: Any | None = None,
        queue_url: str | None = None,
    ) -> None:
        """``client`` replaces the boto3 SQS client (tests)."""
        s = settings or Settings()
        url = queue_url or s.intake_queue_url
        if not url:
            raise ValueError("no queue: set INTAKE_QUEUE_URL")
        self.queue_url = url
        self.client = client or boto3.client("sqs", region_name=s.aws_region)

    async def receive(self, *, max_messages: int = 1, wait_s: int = 20) -> list[QueueMessage]:
        def run() -> list[QueueMessage]:
            resp = self.client.receive_message(
                QueueUrl=self.queue_url,
                MaxNumberOfMessages=max(1, min(max_messages, MAX_BATCH)),
                WaitTimeSeconds=max(0, min(wait_s, MAX_WAIT_S)),
                MessageSystemAttributeNames=["ApproximateReceiveCount"],
            )
            return [
                QueueMessage(
                    id=m["MessageId"],
                    body=m["Body"],
                    receipt=m["ReceiptHandle"],
                    receive_count=int(m.get("Attributes", {}).get("ApproximateReceiveCount", 1)),
                )
                for m in resp.get("Messages", [])
            ]

        return await asyncio.to_thread(run)

    async def delete(self, message: QueueMessage) -> None:
        await asyncio.to_thread(
            self.client.delete_message, QueueUrl=self.queue_url, ReceiptHandle=message.receipt
        )

    async def extend(self, message: QueueMessage, seconds: int) -> None:
        await asyncio.to_thread(
            self.client.change_message_visibility,
            QueueUrl=self.queue_url,
            ReceiptHandle=message.receipt,
            VisibilityTimeout=seconds,
        )
