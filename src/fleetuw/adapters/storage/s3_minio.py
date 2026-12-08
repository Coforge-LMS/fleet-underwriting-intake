"""ObjectStore over the S3 API (MinIO), ADR-004.

The sha256 of every object is stored as user metadata (``x-amz-meta-sha256``), so ``stat``
returns a content-pinned ref without downloading, and a put of identical bytes is skipped
(seeding is idempotent). The ``minio`` client is synchronous; calls run in a
worker thread so the FastAPI event loop is never blocked.
"""

import asyncio
import hashlib
import io
from collections.abc import Mapping
from datetime import timedelta
from urllib.parse import urlsplit

from minio import Minio
from minio.error import S3Error

from fleetuw.config.settings import Settings
from fleetuw.contracts.refs import ObjectRef
from fleetuw.ports.storage import ObjectIntegrityError, ObjectNotFoundError

SHA_META = "sha256"
_MISSING = frozenset({"NoSuchKey", "NoSuchObject", "NoSuchBucket"})


class MinioObjectStore:
    def __init__(
        self,
        *,
        settings: Settings | None = None,
        endpoint: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
        secure: bool | None = None,
        public_endpoint: str | None = None,
    ) -> None:
        s = settings or Settings()
        self.client = Minio(
            endpoint or s.minio_endpoint,
            access_key=access_key or s.minio_access_key,
            secret_key=secret_key or s.minio_secret_key.get_secret_value(),
            secure=s.minio_secure if secure is None else secure,
        )
        # Presigned URLs embed (and sign) the host, so they are signed by a client on the
        # browser-facing URL. A fixed region means signing needs no round trip to that host.
        public = public_endpoint or s.minio_public_url
        self.signer = self.client
        if public:
            url = urlsplit(public)
            self.signer = Minio(
                url.netloc,
                access_key=access_key or s.minio_access_key,
                secret_key=secret_key or s.minio_secret_key.get_secret_value(),
                secure=url.scheme == "https",
                region="us-east-1",
            )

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

    async def presigned_get_url(self, ref: ObjectRef, *, expires_s: int = 900) -> str:
        return await asyncio.to_thread(
            self.signer.presigned_get_object, ref.bucket, ref.key, timedelta(seconds=expires_s)
        )

    async def put_if_changed(
        self, bucket: str, key: str, data: bytes, *, content_type: str
    ) -> tuple[ObjectRef, bool]:
        """Put unless the stored sha256 already matches; returns (ref, written)."""
        return await asyncio.to_thread(self._put_if_changed, bucket, key, data, content_type)

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        def run() -> list[str]:
            objs = self.client.list_objects(bucket, prefix=prefix or None, recursive=True)
            return sorted(str(o.object_name) for o in objs)

        return await asyncio.to_thread(run)

    async def delete(self, bucket: str, key: str) -> None:
        await asyncio.to_thread(self.client.remove_object, bucket, key)

    async def read(self, bucket: str, key: str) -> bytes:
        """Unverified read of the current object (``ObjectNotFoundError`` when absent)."""
        return await asyncio.to_thread(self._get, bucket, key)

    # ── beyond the port (admin) ─────────────────────────────────────────────────────────
    async def ensure_buckets(self, buckets: tuple[str, ...]) -> None:
        def run() -> None:
            for b in buckets:
                if not self.client.bucket_exists(b):
                    self.client.make_bucket(b)

        await asyncio.to_thread(run)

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
        meta: dict[str, str | list[str] | tuple[str]] = {**(metadata or {}), SHA_META: sha}
        self.client.put_object(
            bucket, key, io.BytesIO(data), len(data), content_type=content_type, metadata=meta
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
            resp = self.client.get_object(bucket, key)
        except S3Error as e:
            if e.code in _MISSING:
                raise ObjectNotFoundError(f"s3://{bucket}/{key}") from None
            raise
        try:
            return bytes(resp.read())
        finally:
            resp.close()
            resp.release_conn()

    def _stat(self, bucket: str, key: str) -> ObjectRef | None:
        try:
            st = self.client.stat_object(bucket, key)
        except S3Error as e:
            if e.code in _MISSING:
                return None
            raise
        meta = {k.lower(): v for k, v in (st.metadata or {}).items()}
        sha = meta.get(f"x-amz-meta-{SHA_META}")
        if sha is None:  # written by another client: hash it once
            sha = hashlib.sha256(self._get(bucket, key)).hexdigest()
        return ObjectRef(
            bucket=bucket, key=key, sha256=str(sha), size=st.size, content_type=st.content_type
        )
