"""Gravação de chunks de um documento, no tenant da transação corrente."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from insera_core import Chunk, ChunkType
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


def vector_literal(vector: Sequence[float]) -> str:
    """Formato de entrada do pgvector: ``[0.1,0.2,...]``."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


async def replace_chunks(
    conn: AsyncConnection,
    document_id: UUID,
    chunks: Sequence[Chunk],
    *,
    embeddings: Sequence[Sequence[float]] | None = None,
    embedding_model: str | None = None,
) -> int:
    """Substitui todos os chunks do documento. Idempotente entre tentativas."""
    if (embeddings is None) != (embedding_model is None):
        raise ValueError("embeddings e embedding_model andam juntos")
    if embeddings is not None and len(embeddings) != len(chunks):
        raise ValueError("um embedding por chunk")
    await conn.execute(text("DELETE FROM chunks WHERE document_id = :d"), {"d": document_id})
    if not chunks:
        return 0
    await conn.execute(
        text(
            "INSERT INTO chunks (tenant_id, document_id, ordinal, content, content_hash,"
            " page_start, page_end, section_path, chunk_type, token_count,"
            " embedding, embedding_model, context)"
            " VALUES (insera_current_tenant(), :d, :ordinal, :content, :hash,"
            " :page_start, :page_end, :section_path, :chunk_type, :token_count,"
            " CAST(:embedding AS halfvec), :model, :context)"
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
                "embedding": None if embeddings is None else vector_literal(embeddings[i]),
                "model": embedding_model,
                "context": c.context,
            }
            for i, c in enumerate(chunks)
        ],
    )
    return len(chunks)


@dataclass(frozen=True, slots=True)
class StoredChunk:
    id: UUID
    chunk: Chunk


async def chunks_missing_embedding(
    conn: AsyncConnection, document_id: UUID, model: str
) -> list[StoredChunk]:
    """Chunks sem vetor, ou com vetor de outro modelo."""
    rows = await conn.execute(
        text(
            "SELECT id, ordinal, content, content_hash, page_start, page_end,"
            " section_path, chunk_type, token_count, context FROM chunks"
            " WHERE document_id = :d AND embedding_model IS DISTINCT FROM :model"
            " ORDER BY ordinal"
        ),
        {"d": document_id, "model": model},
    )
    return [
        StoredChunk(
            r.id,
            Chunk(
                ordinal=r.ordinal,
                content=r.content,
                content_hash=r.content_hash,
                page_start=r.page_start,
                page_end=r.page_end,
                section_path=tuple(r.section_path or ()),
                chunk_type=ChunkType(r.chunk_type),
                token_count=r.token_count,
                context=r.context,
            ),
        )
        for r in rows
    ]


async def set_embeddings(
    conn: AsyncConnection, vectors: Sequence[tuple[UUID, Sequence[float]]], model: str
) -> None:
    if not vectors:
        return
    await conn.execute(
        text(
            "UPDATE chunks SET embedding = CAST(:embedding AS halfvec), embedding_model = :model"
            " WHERE id = :id"
        ),
        [{"id": i, "embedding": vector_literal(v), "model": model} for i, v in vectors],
    )
