"""S3 bucket notifications: how a manifest PUT in the inbox starts intake.

The same shape reaches the AWS worker (from SQS) and the on-prem webhook (from MinIO).
"""

from urllib.parse import unquote_plus

from pydantic import BaseModel, Field

from fleetuw.config.infra import INBOX_TRIGGER_SUFFIX


class _S3Bucket(BaseModel):
    name: str


class _S3Object(BaseModel):
    key: str  # URL-encoded: a space arrives as "+"


class _S3(BaseModel):
    bucket: _S3Bucket
    object: _S3Object


class _Record(BaseModel):
    s3: _S3


class S3Event(BaseModel):
    """The subset of a notification intake needs. Extra fields (MinIO's ``EventName``) are
    ignored. S3 sends one ``s3:TestEvent`` (no ``Records``) when a notification is saved.
    """

    Event: str | None = None
    Records: list[_Record] = Field(default_factory=list)


def manifest_keys(event: S3Event, bucket: str) -> list[str]:
    """Decoded keys in ``bucket`` (the real, prefixed name) that end in ``manifest.json``."""
    keys = (unquote_plus(r.s3.object.key) for r in event.Records if r.s3.bucket.name == bucket)
    return [k for k in keys if k.endswith(INBOX_TRIGGER_SUFFIX)]
