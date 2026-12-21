"""Entidades de documento e chunk, independentes de banco e de parser."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID


class DocumentStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"
    DELETING = "deleting"


class ChunkType(StrEnum):
    TEXT = "text"
    TABLE = "table"
    HEADER = "header"


@dataclass(frozen=True, slots=True)
class Document:
    id: UUID
    tenant_id: UUID
    filename: str
    mime_type: str
    sha256: str
    storage_key: str
    status: DocumentStatus
    size_bytes: int | None = None
    page_count: int | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class Chunk:
    """Trecho indexável de um documento, com proveniência de página.

    ``content`` é o texto exibido na citação e indexado no full-text.
    O texto enviado ao modelo de embedding inclui um cabeçalho contextual
    (ver ``insera_ingestion.chunker.contextual_text``).
    """

    ordinal: int
    content: str
    page_start: int
    page_end: int
    section_path: tuple[str, ...]
    chunk_type: ChunkType
    token_count: int
    content_hash: str = field(default="")
    context: str = ""
    """Identificação do documento (título, partes, número), repetida em todos os
    chunks para busca: a cláusula da multa não diz de que contrato é."""

    def __post_init__(self) -> None:
        if self.page_start < 1 or self.page_end < self.page_start:
            raise ValueError(f"páginas inválidas: {self.page_start}-{self.page_end}")
        if not self.content_hash:
            digest = hashlib.sha256(self.content.encode()).hexdigest()
            object.__setattr__(self, "content_hash", digest)
