from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from insera_core import EmbeddingProvider, TenantContext
from insera_db import SearchHit, hybrid_search, tenant_transaction
from sqlalchemy.ext.asyncio import AsyncEngine


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    """Parâmetros do plano: 40 candidatos por lado, RRF com k=60, 12 finais."""

    top_k: int = 12
    vector_candidates: int = 40
    lexical_candidates: int = 40
    rrf_k: int = 60
    vector_weight: float = 1.0
    lexical_weight: float = 1.0


@dataclass(frozen=True, slots=True)
class Retrieval:
    hits: list[SearchHit]
    embed_ms: float
    search_ms: float


class HybridRetriever:
    def __init__(
        self,
        engine: AsyncEngine,
        embedder: EmbeddingProvider | None,
        config: RetrievalConfig | None = None,
    ) -> None:
        """Sem ``embedder``, a busca é só lexical."""
        self.engine = engine
        self.embedder = embedder
        self.config = config or RetrievalConfig()

    async def retrieve(
        self,
        tenant: TenantContext,
        question: str,
        *,
        document_ids: Sequence[UUID] | None = None,
    ) -> Retrieval:
        cfg = self.config
        started = time.perf_counter()
        vector = None
        # Fora da transação: a chamada externa não pode segurar conexão do pool.
        if self.embedder is not None and cfg.vector_candidates > 0:
            vector = await self.embedder.embed_query(question)
        embedded = time.perf_counter()
        async with tenant_transaction(self.engine, tenant) as conn:
            hits = await hybrid_search(
                conn,
                question=question,
                embedding=vector,
                model=self.embedder.model if self.embedder else None,
                limit=cfg.top_k,
                vector_candidates=cfg.vector_candidates,
                lexical_candidates=cfg.lexical_candidates,
                rrf_k=cfg.rrf_k,
                vector_weight=cfg.vector_weight,
                lexical_weight=cfg.lexical_weight,
                document_ids=document_ids,
            )
        done = time.perf_counter()
        return Retrieval(hits, (embedded - started) * 1000, (done - embedded) * 1000)
