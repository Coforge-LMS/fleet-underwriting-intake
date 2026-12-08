"""The submission package manifest: ``submissions-inbox/{sid}/manifest.json``.

Written last, after every file of the package; its PUT triggers the bucket notification
that starts intake. It lists files by name, kind and sha256 only:
identifying ACORD forms and editions is intake's job, not the manifest's.
"""

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from fleetuw.contracts.refs import Sha256

MANIFEST_NAME = "manifest.json"


class FileKind(StrEnum):
    EMAIL = "email"
    PDF = "pdf"
    SPREADSHEET = "spreadsheet"


class ManifestFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[A-Za-z0-9_.\-/]+$", description="Path relative to the package")
    kind: FileKind
    sha256: Sha256
    size: int = Field(ge=0)
    content_type: str


class SubmissionManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["1"] = "1"
    submission_id: str = Field(pattern=r"^SUB-\d{4}-\d{4}$")
    broker_code: str
    insured_name: str
    received_at: AwareDatetime
    files: list[ManifestFile] = Field(min_length=1)

    def file(self, name: str) -> ManifestFile | None:
        return next((f for f in self.files if f.name == name), None)
