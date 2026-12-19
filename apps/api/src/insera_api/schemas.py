from __future__ import annotations

from uuid import UUID

from insera_core import Document, DocumentStatus
from pydantic import BaseModel


class DocumentOut(BaseModel):
    id: UUID
    filename: str
    status: DocumentStatus
    sha256: str
    size_bytes: int | None
    page_count: int | None
    error: str | None

    @classmethod
    def of(cls, d: Document) -> DocumentOut:
        return cls(
            id=d.id,
            filename=d.filename,
            status=d.status,
            sha256=d.sha256,
            size_bytes=d.size_bytes,
            page_count=d.page_count,
            error=d.error,
        )


class DocumentList(BaseModel):
    items: list[DocumentOut]
