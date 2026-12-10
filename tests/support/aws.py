"""In-memory stand-ins for the boto3 clients the AWS adapters use.

Each answers only the calls its adapter makes, the way AWS does, errors included, so the
contract suites check the adapter's own logic without a network or credentials.
"""

import io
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
