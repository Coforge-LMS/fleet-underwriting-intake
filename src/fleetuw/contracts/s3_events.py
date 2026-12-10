"""Bucket notifications: S3's event format, which MinIO copies, so one model reads both.

On-prem, MinIO posts it to the API webhook; on AWS, S3 sends it to the SQS inbox queue and the
worker reads it from the message body. Only the fields intake needs are modelled.

S3 also sends one ``s3:TestEvent`` (no ``Records``) when a notification is saved; it carries
no keys. Keys arrive URL-encoded (a space as ``+``).
"""

from urllib.parse import unquote_plus

from pydantic import BaseModel, Field

from fleetuw.config.infra import INBOX_TRIGGER_SUFFIX


class S3Bucket(BaseModel):
    name: str


class S3Object(BaseModel):
    key: str


class S3Entity(BaseModel):
    bucket: S3Bucket
    object: S3Object


class S3Record(BaseModel):
    s3: S3Entity


class S3Event(BaseModel):
    """The subset of an S3/MinIO bucket notification intake needs. Extra fields are ignored."""

    EventName: str | None = None  # MinIO only
    Event: str | None = None  # S3's one-time test event: "s3:TestEvent"
    Records: list[S3Record] = Field(default_factory=list)

    @property
    def is_test_event(self) -> bool:
        return self.Event == "s3:TestEvent"


def manifest_keys(event: S3Event, bucket: str) -> list[str]:
    """Decoded keys in ``bucket`` that end in ``manifest.json``: each starts one intake run.

    ``bucket`` is the name the notification carries: the real S3 name on AWS (with its
    prefix), the logical name on MinIO.
    """
    keys = (unquote_plus(r.s3.object.key) for r in event.Records if r.s3.bucket.name == bucket)
    return [k for k in keys if k.endswith(INBOX_TRIGGER_SUFFIX)]
