"""In-memory ``ObjectStore``."""

import hashlib
from collections.abc import Mapping

from fleetuw.contracts.refs import ObjectRef
from fleetuw.ports.storage import ObjectIntegrityError, ObjectNotFoundError


class InMemoryObjectStore:
    def __init__(self, name: str = "memory") -> None:
        self.name = name
        self._objects: dict[tuple[str, str], tuple[bytes, str]] = {}

    async def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectRef:
        self._objects[(bucket, key)] = (data, content_type)
        return self._ref(bucket, key, data, content_type)

    async def get_bytes(self, ref: ObjectRef) -> bytes:
        try:
            data, _ = self._objects[(ref.bucket, ref.key)]
        except KeyError:
            raise ObjectNotFoundError(ref.uri) from None
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise ObjectIntegrityError(f"{ref.uri} changed since the ref was issued")
        return data

    async def stat(self, bucket: str, key: str) -> ObjectRef | None:
        found = self._objects.get((bucket, key))
        return None if found is None else self._ref(bucket, key, *found)

    async def presigned_get_url(self, ref: ObjectRef, *, expires_s: int = 900) -> str:
        return f"memory://{self.name}/{ref.bucket}/{ref.key}?expires={expires_s}"

    @staticmethod
    def _ref(bucket: str, key: str, data: bytes, content_type: str) -> ObjectRef:
        return ObjectRef(
            bucket=bucket,
            key=key,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
            content_type=content_type,
        )

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]:
        return sorted(k for b, k in self._objects if b == bucket and k.startswith(prefix))

    async def delete(self, bucket: str, key: str) -> None:
        self._objects.pop((bucket, key), None)

    async def read(self, bucket: str, key: str) -> bytes:
        try:
            return self._objects[(bucket, key)][0]
        except KeyError:
            raise ObjectNotFoundError(f"s3://{bucket}/{key}") from None

    async def put_if_changed(
        self, bucket: str, key: str, data: bytes, *, content_type: str
    ) -> tuple[ObjectRef, bool]:
        current = await self.stat(bucket, key)
        if current is not None and current.sha256 == hashlib.sha256(data).hexdigest():
            return current, False
        return await self.put_bytes(bucket, key, data, content_type=content_type), True
