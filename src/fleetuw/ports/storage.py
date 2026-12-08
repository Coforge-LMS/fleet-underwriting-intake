"""ObjectStore: S3-compatible blob storage (MinIO), addressed by content-pinned refs."""

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from pydantic import BaseModel

from fleetuw.contracts.refs import ObjectRef

JSON = "application/json"


class ObjectNotFoundError(LookupError):
    pass


class ObjectIntegrityError(ValueError):
    """Stored bytes no longer match the ref's sha256 (overwritten or corrupted)."""


@runtime_checkable
class ObjectStore(Protocol):
    async def put_bytes(
        self,
        bucket: str,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        metadata: Mapping[str, str] | None = None,
    ) -> ObjectRef:
        """Store bytes and return a ref pinned to their sha256. Same bytes → same ref."""
        ...

    async def get_bytes(self, ref: ObjectRef) -> bytes:
        """Read and verify against ``ref.sha256`` (``ObjectIntegrityError`` on mismatch)."""
        ...

    async def stat(self, bucket: str, key: str) -> ObjectRef | None:
        """Ref of the current object at ``bucket/key``, or ``None``."""
        ...

    async def presigned_get_url(self, ref: ObjectRef, *, expires_s: int = 900) -> str: ...

    async def put_if_changed(
        self, bucket: str, key: str, data: bytes, *, content_type: str
    ) -> tuple[ObjectRef, bool]:
        """Put unless the stored sha256 already matches; returns (ref, written)."""
        ...

    async def read(self, bucket: str, key: str) -> bytes:
        """Unverified read of the current object (``ObjectNotFoundError`` when absent)."""
        ...

    async def list_keys(self, bucket: str, prefix: str = "") -> list[str]: ...

    async def delete(self, bucket: str, key: str) -> None:
        """Delete the object; deleting a missing one is not an error."""
        ...


async def put_model(store: ObjectStore, bucket: str, key: str, model: BaseModel) -> ObjectRef:
    return await store.put_bytes(bucket, key, model.model_dump_json().encode(), content_type=JSON)


async def get_model[M: BaseModel](store: ObjectStore, ref: ObjectRef, model: type[M]) -> M:
    return model.model_validate_json(await store.get_bytes(ref))
