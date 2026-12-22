"""Busca híbrida: vetorial (HNSW) e lexical (full-text), fundidas por RRF em SQL.

A conexão precisa vir de ``tenant_transaction``. O RLS já filtra o tenant; o
``WHERE tenant_id`` explícito é a segunda camada.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from insera_db.chunks import vector_literal


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: UUID
    document_id: UUID
    filename: str
    ordinal: int
    content: str
    page_start: int
    page_end: int
    section_path: tuple[str, ...]
    score: float
    vector_rank: int | None
    lexical_rank: int | None
    context: str = ""


# MATERIALIZED em todos os CTEs: logo após uma carga o planner ainda não tem
# estatísticas, estima 1 linha e recalcularia agregados a cada linha (2 s em vez
# de 50 ms com 830 chunks).
#
# Lexical é BM25 calculado em SQL: ts_rank_cd não tem IDF, e "contrato" pesaria o
# mesmo que um nome próprio. A pergunta vira um OR dos seus lexemas. Custo linear
# nos chunks do tenant que casam com algum termo; acima de ~100 mil chunks por
# tenant, trocar por um índice BM25.
_SQL = """
WITH q AS MATERIALIZED (
  SELECT array_agg(lexeme) AS lexemes,
         to_tsquery('simple', string_agg(quote_literal(lexeme), ' | ')) AS tsq
    FROM unnest(to_tsvector('portuguese', unaccent_immutable(:question)))
),
stats AS MATERIALIZED (
  SELECT count(*) AS n, greatest(avg(length(tsv)), 1) AS avgdl
    FROM chunks
   WHERE tenant_id = insera_current_tenant() AND :lexical_candidates > 0
),
matches AS MATERIALIZED (
  SELECT c.id, c.document_id, c.content_hash, length(c.tsv) AS dl,
         cardinality(t.positions) AS tf,
         count(*) OVER (PARTITION BY t.lexeme) AS df
    FROM q
    JOIN chunks c ON c.tsv @@ q.tsq
   CROSS JOIN LATERAL unnest(c.tsv) AS t
   WHERE c.tenant_id = insera_current_tenant()
     AND :lexical_candidates > 0
     AND t.lexeme = ANY (q.lexemes)
),
vec AS MATERIALIZED (
  SELECT id, row_number() OVER (ORDER BY distance, content_hash, id) AS rank
    FROM (
      SELECT c.id, c.content_hash,
             c.embedding <=> CAST(:embedding AS halfvec(1024)) AS distance
        FROM chunks c
       WHERE CAST(:embedding AS halfvec(1024)) IS NOT NULL
         AND c.tenant_id = insera_current_tenant()
         AND c.embedding_model = :model
         AND (CAST(:documents AS jsonb) IS NULL
              OR CAST(:documents AS jsonb) ? c.document_id::text)
       ORDER BY c.embedding <=> CAST(:embedding AS halfvec(1024))
       LIMIT :vector_candidates
    ) v
),
lex AS MATERIALIZED (
  SELECT id, row_number() OVER (ORDER BY relevance DESC, content_hash, id) AS rank
    FROM (
      SELECT m.id, m.content_hash,
             sum(ln(1 + (s.n - m.df + 0.5) / (m.df + 0.5))
                 * m.tf * 2.2 / (m.tf + 1.2 * (0.25 + 0.75 * m.dl / s.avgdl))) AS relevance
        FROM matches m
       CROSS JOIN stats s
       WHERE CAST(:documents AS jsonb) IS NULL
          OR CAST(:documents AS jsonb) ? m.document_id::text
       GROUP BY m.id, m.content_hash
       ORDER BY relevance DESC, m.content_hash, m.id
       LIMIT :lexical_candidates
    ) l
),
fused AS MATERIALIZED (
  SELECT id,
         coalesce(:vector_weight / (:rrf_k + vec.rank), 0)
           + coalesce(:lexical_weight / (:rrf_k + lex.rank), 0) AS score,
         vec.rank AS vector_rank,
         lex.rank AS lexical_rank
    FROM vec FULL OUTER JOIN lex USING (id)
)
SELECT c.id, c.document_id, d.filename, c.ordinal, c.content, c.page_start, c.page_end,
       c.section_path, c.context, f.score, f.vector_rank, f.lexical_rank
  FROM fused f
  JOIN chunks c ON c.tenant_id = insera_current_tenant() AND c.id = f.id
  JOIN documents d ON d.tenant_id = c.tenant_id AND d.id = c.document_id
 WHERE d.status = 'indexed'
 ORDER BY f.score DESC, c.content_hash, c.id
 LIMIT :limit
"""


async def hybrid_search(
    conn: AsyncConnection,
    *,
    question: str,
    embedding: Sequence[float] | None,
    model: str | None,
    limit: int,
    vector_candidates: int,
    lexical_candidates: int,
    rrf_k: int,
    vector_weight: float,
    lexical_weight: float,
    document_ids: Sequence[UUID] | None = None,
) -> list[SearchHit]:
    """``embedding=None`` faz busca só lexical; ``lexical_candidates=0``, só vetorial."""
    # Com RLS o filtro é aplicado depois do índice HNSW; a varredura iterativa
    # (pgvector >= 0.8) continua até juntar os candidatos do tenant. SET LOCAL:
    # vale só nesta transação.
    await conn.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
    await conn.execute(
        text("SELECT set_config('hnsw.ef_search', :ef, true)"),
        {"ef": str(min(1000, max(100, 2 * vector_candidates)))},
    )
    rows = await conn.execute(
        text(_SQL),
        {
            "question": question,
            "embedding": None if embedding is None else vector_literal(embedding),
            "model": model,
            "documents": None
            if document_ids is None
            else json.dumps([str(d) for d in document_ids]),
            "vector_candidates": vector_candidates,
            "lexical_candidates": lexical_candidates,
            "rrf_k": rrf_k,
            "vector_weight": float(vector_weight),
            "lexical_weight": float(lexical_weight),
            "limit": limit,
        },
    )
    return [
        SearchHit(
            chunk_id=r.id,
            document_id=r.document_id,
            filename=r.filename,
            ordinal=r.ordinal,
            content=r.content,
            page_start=r.page_start,
            page_end=r.page_end,
            section_path=tuple(r.section_path or ()),
            score=float(r.score),
            vector_rank=r.vector_rank,
            lexical_rank=r.lexical_rank,
            context=r.context,
        )
        for r in rows
    ]
