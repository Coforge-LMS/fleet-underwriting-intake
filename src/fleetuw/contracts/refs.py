"""References to objects in the store: bucket, key and the sha256 of the bytes."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
BucketName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")]
ObjectKey = Annotated[str, StringConstraints(min_length=1, max_length=1024, pattern=r"^[^/]")]


class ObjectRef(BaseModel):
    """An immutable object in MinIO/S3, pinned by content hash."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bucket: BucketName
    key: ObjectKey
    sha256: Sha256
    size: int | None = Field(default=None, ge=0)
    content_type: str | None = None

    @property
    def uri(self) -> str:
        return f"s3://{self.bucket}/{self.key}"
