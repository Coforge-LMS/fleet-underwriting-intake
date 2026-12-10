"""ObjectStore over the S3 API with boto3: Amazon S3 (FLEETUW_ENV=aws) or MinIO (onprem,
ADR-004, through ``minio_client``).

The sha256 of every object is stored as user metadata (``x-amz-meta-sha256``), so ``stat``
returns a content-pinned ref without downloading, a put of identical bytes can be skipped
(seeding is idempotent), and reads are checked against the ref. On AWS:

- Credentials: none are configured. boto3 finds them itself: the ECS task role on Fargate,
  your AWS CLI login on a laptop. From a private subnet, requests reach S3 through the S3
  gateway endpoint, with no internet route.
- Bucket names: S3 names are global, so the logical names in ``fleetuw.config.infra``
  (``submissions-inbox``, ``artifacts``) are stored as ``<S3_BUCKET_PREFIX><name>``. Every
  ``ObjectRef`` keeps the logical name, so the agent's code and artifacts are the same on
  both environments.

Only "no such key/bucket" means missing. Anything else, such as ``AccessDenied``, is raised,
so a missing IAM permission fails loudly. Note that S3 answers a HEAD on a missing key with
403, not 404, unless the caller may ``s3:ListBucket``: the task role grants that on the
artifacts prefix so the worker's duplicate check can see "not written yet".

boto3 is synchronous; calls run in a worker thread so the event loop is never blocked.
"""

import asyncio
import hashlib
from collections.abc import Mapping
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from fleetuw.config.settings import Settings
from fleetuw.contracts.refs import ObjectRef
from fleetuw.ports.storage import ObjectIntegrityError, ObjectNotFoundError

SHA_META = "sha256"
_MISSING = frozenset({"NoSuchKey", "NoSuchBucket", "404", "NotFound"})


def minio_client(settings: Settings) -> Any:
    """A boto3 S3 client for the compose MinIO (``MINIO_*`` settings)."""
    scheme = "https" if settings.minio_secure else "http"
    return boto3.client(
        "s3",
        endpoint_url=f"{scheme}://{settings.minio_endpoint}",
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key.get_secret_value(),
        region_name="us-east-1",  # MinIO's default region
        # "minio:9000" is not a DNS bucket host; checksums only where S3 requires them.
        config=Config(
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


class S3ObjectStore:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        client: Any | None = None,
        bucket_prefix: str | None = None,
    ) -> None:
        """``client`` replaces the boto3 S3 client (tests)."""
        s = settings or Settings()
        self.client = client or boto3.client("s3", region_name=s.aws_region)
        self.bucket_prefix = s.s3_bucket_prefix if bucket_prefix is None else bucket_prefix

    def physical(self, bucket: str) -> str:
        """The real S3 bucket behind a logical name."""
        return f"{self.bucket_prefix}{bucket}"

    # ── port ────────────────────────────────────────────────────────────────────────────
    async def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectRef:
        return await asyncio.to_thread(self._put, bucket, key, data, content_type, metadata)

    async def get_bytes(self, ref: ObjectRef) -> bytes:
        data = await asyncio.to_thread(self._get, ref.bucket, ref.key)
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise ObjectIntegrityError(f"{ref.uri} changed since the ref was issued")
        return data

    async def stat(self, bucket: str, key: str) -> ObjectRef | None:
        return await asyncio.to_thread(self._stat, bucket, key)

    async def put_if_changed(
        self, bucket: str, key: str, data: bytes, *, content_type: str
    ) -> tuple[ObjectRef, bool]:
        """Put unless the stored sha256 already matches; returns (ref, written)."""
        return await asyncio.to_thread(self._put_if_changed, bucket, key, data, content_type)

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        def run() -> list[str]:
            pages = self.client.get_paginator("list_objects_v2").paginate(
                Bucket=self.physical(bucket), Prefix=prefix
            )
            return sorted(o["Key"] for page in pages for o in page.get("Contents", []))

        return await asyncio.to_thread(run)

    # ── sync internals ──────────────────────────────────────────────────────────────────
    def _put(
        self,
        bucket: str,
        key: str,
        data: bytes,
        content_type: str,
        metadata: Mapping[str, str] | None,
    ) -> ObjectRef:
        sha = hashlib.sha256(data).hexdigest()
        self.client.put_object(
            Bucket=self.physical(bucket),
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata={**(metadata or {}), SHA_META: sha},
        )
        return ObjectRef(
            bucket=bucket, key=key, sha256=sha, size=len(data), content_type=content_type
        )

    def _put_if_changed(
        self, bucket: str, key: str, data: bytes, content_type: str
    ) -> tuple[ObjectRef, bool]:
        current = self._stat(bucket, key)
        sha = hashlib.sha256(data).hexdigest()
        if current is not None and current.sha256 == sha:
            return current, False
        return self._put(bucket, key, data, content_type, None), True

    def _get(self, bucket: str, key: str) -> bytes:
        try:
            resp = self.client.get_object(Bucket=self.physical(bucket), Key=key)
        except ClientError as e:
            if _code(e) in _MISSING:
                raise ObjectNotFoundError(f"s3://{self.physical(bucket)}/{key}") from None
            raise
        body = resp["Body"]
        try:
            return bytes(body.read())
        finally:
            body.close()

    def _stat(self, bucket: str, key: str) -> ObjectRef | None:
        try:
            head = self.client.head_object(Bucket=self.physical(bucket), Key=key)
        except ClientError as e:
            if _code(e) in _MISSING:
                return None
            raise
        # boto3 returns user metadata without the x-amz-meta- prefix.
        sha = {k.lower(): v for k, v in (head.get("Metadata") or {}).items()}.get(SHA_META)
        if sha is None:  # uploaded by another client (aws s3 cp): hash it once
            sha = hashlib.sha256(self._get(bucket, key)).hexdigest()
        return ObjectRef(
            bucket=bucket,
            key=key,
            sha256=str(sha),
            size=int(head["ContentLength"]),
            content_type=head.get("ContentType") or "application/octet-stream",
        )


def _code(e: ClientError) -> str:
    return str(e.response.get("Error", {}).get("Code", ""))
