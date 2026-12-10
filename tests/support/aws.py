"""In-memory stand-ins for the boto3 clients the AWS adapters use (S3, SQS).

Each answers only the calls its adapter makes, the way AWS does, errors included, so the
contract suites check the adapter's own logic without a network or credentials.
"""

import io
import itertools
from typing import Any

from botocore.exceptions import ClientError


def client_error(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class FakeS3Client:
    """Buckets exist when created; objects keep body, content type and user metadata."""

    def __init__(self, buckets: set[str]) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.buckets = buckets

    def _bucket(self, bucket: str, op: str) -> None:
        if bucket not in self.buckets:
            raise client_error("NoSuchBucket", op)

    def put_object(
        self, *, Bucket: str, Key: str, Body: bytes, ContentType: str, Metadata: dict[str, str]
    ) -> dict[str, Any]:
        self._bucket(Bucket, "PutObject")
        self.objects[(Bucket, Key)] = {
            "Body": bytes(Body),
            "ContentType": ContentType,
            "Metadata": {k.lower(): v for k, v in Metadata.items()},
        }
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self._bucket(Bucket, "GetObject")
        if (Bucket, Key) not in self.objects:
            raise client_error("NoSuchKey", "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)]["Body"])}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if (Bucket, Key) not in self.objects:
            raise client_error("404", "HeadObject")  # HEAD has no body, so S3 sends only the status
        o = self.objects[(Bucket, Key)]
        return {
            "ContentLength": len(o["Body"]),
            "ContentType": o["ContentType"],
            "Metadata": o["Metadata"],
        }

    def get_paginator(self, name: str) -> "FakeS3Client":
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        self._bucket(Bucket, "ListObjectsV2")
        keys = sorted(k for b, k in self.objects if b == Bucket and k.startswith(Prefix))
        # Two pages when there is more than one key, to exercise the paginator.
        pages = [keys[:1], keys[1:]] if len(keys) > 1 else [keys]
        return [{"Contents": [{"Key": k} for k in page]} if page else {} for page in pages]


class ManualClock:
    """A clock the test moves forward: visibility timeouts without sleeping."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeSqsClient:
    """One standard queue: receive hides a message for the queue's visibility timeout."""

    def __init__(self, queue_url: str, clock: ManualClock, visibility_s: int = 900) -> None:
        self.queue_url = queue_url
        self.clock = clock
        self.visibility_s = visibility_s
        self.messages: dict[str, dict[str, Any]] = {}
        self.receive_calls: list[dict[str, Any]] = []
        self._ids = itertools.count(1)

    def send(self, body: str) -> str:
        """What S3 does when the notification fires (the worker never sends)."""
        mid = f"m-{next(self._ids)}"
        self.messages[mid] = {"Body": body, "visible_at": 0.0, "count": 0, "receipt": None}
        return mid

    def _url(self, url: str, op: str) -> None:
        if url != self.queue_url:
            raise client_error("AWS.SimpleQueueService.NonExistentQueue", op)

    def receive_message(self, *, QueueUrl: str, **kw: Any) -> dict[str, Any]:
        self._url(QueueUrl, "ReceiveMessage")
        self.receive_calls.append({"QueueUrl": QueueUrl, **kw})
        wanted = kw.get("MessageSystemAttributeNames") or kw.get("AttributeNames") or []
        out: list[dict[str, Any]] = []
        for mid, m in self.messages.items():
            if len(out) >= kw.get("MaxNumberOfMessages", 1):
                break
            if m["visible_at"] > self.clock():
                continue
            m["count"] += 1
            m["receipt"] = f"{mid}-r{m['count']}"
            m["visible_at"] = self.clock() + self.visibility_s
            msg: dict[str, Any] = {
                "MessageId": mid,
                "ReceiptHandle": m["receipt"],
                "Body": m["Body"],
            }
            if "ApproximateReceiveCount" in wanted or "All" in wanted:
                msg["Attributes"] = {"ApproximateReceiveCount": str(m["count"])}
            out.append(msg)
        return {"Messages": out} if out else {}

    def _by_receipt(self, receipt: str, op: str) -> str:
        for mid, m in self.messages.items():
            if m["receipt"] == receipt:
                return mid
        raise client_error("ReceiptHandleIsInvalid", op)

    def delete_message(self, *, QueueUrl: str, ReceiptHandle: str) -> dict[str, Any]:
        self._url(QueueUrl, "DeleteMessage")
        del self.messages[self._by_receipt(ReceiptHandle, "DeleteMessage")]
        return {}

    def change_message_visibility(
        self, *, QueueUrl: str, ReceiptHandle: str, VisibilityTimeout: int
    ) -> dict[str, Any]:
        self._url(QueueUrl, "ChangeMessageVisibility")
        mid = self._by_receipt(ReceiptHandle, "ChangeMessageVisibility")
        self.messages[mid]["visible_at"] = self.clock() + VisibilityTimeout
        return {}
