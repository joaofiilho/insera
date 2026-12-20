"""Repositório de documentos. Toda função recebe uma conexão já amarrada a um
tenant por ``tenant_transaction``; o tenant das linhas novas vem de
``insera_current_tenant()``, nunca de um parâmetro da aplicação."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from insera_core import Document, DocumentStatus, JobKind
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection

from insera_db.jobs import enqueue

_COLUMNS = (
    "id, tenant_id, filename, mime_type, sha256, storage_key, status, size_bytes, page_count, error"
)


def _to_document(row: Row[Any]) -> Document:
    return Document(
        id=row.id,
        tenant_id=row.tenant_id,
        filename=row.filename,
        mime_type=row.mime_type,
        sha256=row.sha256,
        storage_key=row.storage_key,
        status=DocumentStatus(row.status),
        size_bytes=row.size_bytes,
        page_count=row.page_count,
        error=row.error,
    )


@dataclass(frozen=True, slots=True)
class Registration:
    document: Document
    created: bool
    """True quando o documento é novo; False quando o mesmo arquivo já existia."""
    enqueued: bool


async def get_document(conn: AsyncConnection, document_id: UUID) -> Document | None:
    row = (
        await conn.execute(
            text(f"SELECT {_COLUMNS} FROM documents WHERE id = :id"),  # noqa: S608
            {"id": document_id},
        )
    ).one_or_none()
    return _to_document(row) if row else None


async def find_by_sha256(conn: AsyncConnection, sha256: str) -> Document | None:
    row = (
        await conn.execute(
            text(f"SELECT {_COLUMNS} FROM documents WHERE sha256 = :sha"),  # noqa: S608
            {"sha": sha256},
        )
    ).one_or_none()
    return _to_document(row) if row else None


async def list_documents(
    conn: AsyncConnection, *, limit: int = 50, offset: int = 0
) -> list[Document]:
    rows = await conn.execute(
        text(
            f"SELECT {_COLUMNS} FROM documents"  # noqa: S608
            " ORDER BY created_at DESC, id LIMIT :limit OFFSET :offset"
        ),
        {"limit": limit, "offset": offset},
    )
    return [_to_document(r) for r in rows]


async def register_upload(
    conn: AsyncConnection,
    *,
    document_id: UUID,
    filename: str,
    mime_type: str,
    sha256: str,
    storage_key: str,
    size_bytes: int,
) -> Registration:
    """Registra o documento e enfileira a ingestão na mesma transação.

    Idempotente por ``(tenant_id, sha256)``: reenviar o mesmo arquivo devolve o
    documento existente. Se ele tinha falhado, volta para ``pending`` e ganha um
    novo job (reenvio funciona como "tentar de novo").
    """
    row = (
        await conn.execute(
            text(
                "INSERT INTO documents"  # noqa: S608 - colunas fixas, valores por bind
                " (id, tenant_id, filename, mime_type, sha256, storage_key, size_bytes)"
                " VALUES (:id, insera_current_tenant(), :filename, :mime, :sha, :key, :size)"
                " ON CONFLICT (tenant_id, sha256) DO NOTHING"
                f" RETURNING {_COLUMNS}"
            ),
            {
                "id": document_id,
                "filename": filename,
                "mime": mime_type,
                "sha": sha256,
                "key": storage_key,
                "size": size_bytes,
            },
        )
    ).one_or_none()
    if row is not None:
        await enqueue(conn, JobKind.INGEST_DOCUMENT, {"document_id": str(document_id)})
        return Registration(_to_document(row), created=True, enqueued=True)

    existing = (
        await conn.execute(
            text(
                f"SELECT {_COLUMNS} FROM documents WHERE sha256 = :sha FOR UPDATE"  # noqa: S608
            ),
            {"sha": sha256},
        )
    ).one()
    document = _to_document(existing)
    if document.status is DocumentStatus.FAILED:
        document = await set_status(conn, document.id, DocumentStatus.PENDING, error=None)
        await enqueue(conn, JobKind.INGEST_DOCUMENT, {"document_id": str(document.id)})
        return Registration(document, created=False, enqueued=True)
    return Registration(document, created=False, enqueued=False)


async def set_status(
    conn: AsyncConnection,
    document_id: UUID,
    status: DocumentStatus,
    *,
    error: str | None = None,
    page_count: int | None = None,
    metadata: Mapping[str, Any] | None = None,
) -> Document:
    row = (
        await conn.execute(
            text(
                "UPDATE documents SET status = :status, error = :error,"  # noqa: S608
                " page_count = coalesce(:pages, page_count),"
                " metadata = metadata || CAST(:meta AS jsonb),"
                " indexed_at = CASE WHEN :status = 'indexed' THEN now() ELSE indexed_at END"
                f" WHERE id = :id RETURNING {_COLUMNS}"
            ),
            {
                "id": document_id,
                "status": status.value,
                "error": error,
                "pages": page_count,
                "meta": json.dumps(dict(metadata or {})),
            },
        )
    ).one_or_none()
    if row is None:
        raise LookupError(f"documento {document_id} não encontrado neste tenant")
    return _to_document(row)
