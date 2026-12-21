from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from insera_core import EmbeddingError, EmbeddingProvider, Reranker, TenantContext
from insera_db import SearchHit, hybrid_search, tenant_transaction
from sqlalchemy.ext.asyncio import AsyncEngine

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    """Parâmetros do plano: 40 candidatos por lado, RRF com k=60, 12 finais."""

    top_k: int = 12
    vector_candidates: int = 40
    lexical_candidates: int = 40
    rrf_k: int = 60
    vector_weight: float = 1.0
    lexical_weight: float = 1.0
    rerank_candidates: int = 40
    """Quantos resultados do RRF o reranker reordena, quando há um."""


@dataclass(frozen=True, slots=True)
class Retrieval:
    hits: list[SearchHit]
    embed_ms: float
    search_ms: float
    rerank_ms: float = 0.0
    reranked: bool = False


class HybridRetriever:
    def __init__(
        self,
        engine: AsyncEngine,
        embedder: EmbeddingProvider | None,
        config: RetrievalConfig | None = None,
        reranker: Reranker | None = None,
    ) -> None:
        """Sem ``embedder``, a busca é só lexical."""
        self.engine = engine
        self.embedder = embedder
        self.config = config or RetrievalConfig()
        self.reranker = reranker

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
                limit=cfg.top_k if self.reranker is None else max(cfg.top_k, cfg.rerank_candidates),
                vector_candidates=cfg.vector_candidates,
                lexical_candidates=cfg.lexical_candidates,
                rrf_k=cfg.rrf_k,
                vector_weight=cfg.vector_weight,
                lexical_weight=cfg.lexical_weight,
                document_ids=document_ids,
            )
        done = time.perf_counter()
        reranked = False
        if self.reranker is not None and hits:
            try:
                order = await self.reranker.rerank(question, [_passage(h) for h in hits])
                hits, reranked = [hits[i] for i in order], True
            except EmbeddingError as exc:
                # Melhor responder na ordem do RRF do que não responder.
                log.warning("reranker indisponível, mantendo a ordem do RRF: %s", exc)
        return Retrieval(
            hits[: cfg.top_k],
            (embedded - started) * 1000,
            (done - embedded) * 1000,
            (time.perf_counter() - done) * 1000,
            reranked,
        )


def _passage(hit: SearchHit) -> str:
    """O trecho como o reranker o lê: de que documento e seção é, e o texto."""
    return "\n".join(p for p in (hit.context, " > ".join(hit.section_path), hit.content) if p)
