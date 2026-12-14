"""Owned session/user file browser contracts, independent of scientific algorithms."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, TypeAdapter

from .protocol import FileReference, Identifier, PublicModel


class BrowserEntry(PublicModel):
    name: str
    path: str
    kind: Literal["directory", "file"]
    size_bytes: int | None = None
    source: Literal["folder", "input", "run", "artifact", "history", "upload", "attachment", "project"]
    content_type: str = ""
    reference: FileReference | None = None
    run_id: Identifier | None = None
    artifact_id: Identifier | None = None
    attachment_id: Identifier | None = None
    session_id: Identifier | None = None
    project_id: Identifier | None = None
    project_path: str | None = None
    editable: bool = False


class BrowserListing(PublicModel):
    space: Literal["session", "uploads"]
    session_id: Identifier
    path: str
    entries: list[BrowserEntry] = Field(max_length=500)
    truncated: bool = False


class BrowserDocument(PublicModel):
    name: str
    text: str | None
    truncated: bool
    reason: str = ""
    sha256: str | None = None


class ImportFile(PublicModel):
    reference: FileReference
    path: str = Field(min_length=1, max_length=1024)


class FileImportReply(PublicModel):
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    size_bytes: int
    saved: bool


FILE_BROWSER_RESPONSE = TypeAdapter(BrowserListing | BrowserDocument | FileImportReply)
FILE_IMPORT_REQUEST = TypeAdapter(ImportFile)
