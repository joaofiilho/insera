"""Gravação de chunks de um documento, no tenant da transação corrente."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from insera_core import Chunk
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def replace_chunks(conn: AsyncConnection, document_id: UUID, chunks: Sequence[Chunk]) -> int:
    """Substitui todos os chunks do documento. Idempotente entre tentativas."""
    await conn.execute(text("DELETE FROM chunks WHERE document_id = :d"), {"d": document_id})
    if not chunks:
        return 0
    await conn.execute(
        text(
            "INSERT INTO chunks (tenant_id, document_id, ordinal, content, content_hash,"
            " page_start, page_end, section_path, chunk_type, token_count)"
            " VALUES (insera_current_tenant(), :d, :ordinal, :content, :hash,"
            " :page_start, :page_end, :section_path, :chunk_type, :token_count)"
        ),
        [
            {
                "d": document_id,
                "ordinal": c.ordinal,
                "content": c.content,
                "hash": c.content_hash,
                "page_start": c.page_start,
                "page_end": c.page_end,
                "section_path": list(c.section_path),
                "chunk_type": c.chunk_type.value,
                "token_count": c.token_count,
            }
            for c in chunks
        ],
    )
    return len(chunks)
