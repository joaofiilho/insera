"""Busca híbrida contra Postgres real: fusão, lexical em português e isolamento."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence

import pytest
from insera_core import Chunk, ChunkType, DocumentStatus, EmbeddingError, TenantContext
from insera_db import register_upload, replace_chunks, set_status, tenant_transaction
from insera_retrieval import HybridRetriever, RetrievalConfig
from insera_testing import FakeEmbeddings
from sqlalchemy.ext.asyncio import AsyncEngine

TEXTS = [
    "O índice de reajuste anual será o IPCA acumulado em doze meses.",
    "A multa por inexecução parcial é de dez por cento do valor do contrato.",
    "Fica eleito o foro da Comarca de Curitiba para dirimir controvérsias.",
    "A vigência do contrato é de 36 meses contados da assinatura.",
]


async def _index(
    engine: AsyncEngine, tenant: TenantContext, texts: list[str], *, embed: bool = True
) -> uuid.UUID:
    embedder = FakeEmbeddings()
    chunks = [
        Chunk(i, t, i + 1, i + 1, (), ChunkType.TEXT, len(t) // 4) for i, t in enumerate(texts)
    ]
    document_id = uuid.uuid4()
    async with tenant_transaction(engine, tenant) as conn:
        await register_upload(
            conn,
            document_id=document_id,
            filename="contrato.pdf",
            mime_type="application/pdf",
            sha256=uuid.uuid4().hex * 2,
            storage_key=f"tenants/{tenant.tenant_id}/documents/{document_id}",
            size_bytes=1,
        )
        await replace_chunks(
            conn,
            document_id,
            chunks,
            embeddings=await embedder.embed_documents(texts) if embed else None,
            embedding_model=embedder.model if embed else None,
        )
        await set_status(conn, document_id, DocumentStatus.INDEXED)
    return document_id


@pytest.fixture
def tenant(new_tenant: Callable[[], uuid.UUID]) -> TenantContext:
    return TenantContext(new_tenant())


async def test_hybrid_ranks_the_right_chunk_first(
    app_engine: AsyncEngine, tenant: TenantContext
) -> None:
    await _index(app_engine, tenant, TEXTS)
    result = await HybridRetriever(app_engine, FakeEmbeddings()).retrieve(
        tenant, "Qual é o índice de reajuste?"
    )
    top = result.hits[0]
    assert top.content == TEXTS[0]
    assert (top.vector_rank, top.lexical_rank) == (1, 1)
    assert top.page_start == 1


async def test_lexical_only_ignores_accents_and_inflection(
    app_engine: AsyncEngine, tenant: TenantContext
) -> None:
    await _index(app_engine, tenant, TEXTS, embed=False)
    result = await HybridRetriever(app_engine, None).retrieve(tenant, "multas por inexecucao?")
    assert [h.content for h in result.hits] == [TEXTS[1]]
    assert result.hits[0].vector_rank is None


@pytest.mark.parametrize("question", ["", "de a o", "!!! '); DROP TABLE chunks; --", "a'b \\ c:*"])
async def test_odd_questions_do_not_break_the_query(
    app_engine: AsyncEngine, tenant: TenantContext, question: str
) -> None:
    await _index(app_engine, tenant, TEXTS)
    await HybridRetriever(app_engine, None).retrieve(tenant, question)


async def test_vectors_from_another_model_are_ignored(
    app_engine: AsyncEngine, tenant: TenantContext
) -> None:
    await _index(app_engine, tenant, TEXTS)
    retriever = HybridRetriever(app_engine, FakeEmbeddings("outro-modelo"))
    hits = (await retriever.retrieve(tenant, "reajuste")).hits
    assert [h.vector_rank for h in hits] == [None]


async def test_document_filter_and_top_k(app_engine: AsyncEngine, tenant: TenantContext) -> None:
    await _index(app_engine, tenant, TEXTS)
    other = await _index(app_engine, tenant, ["Reajuste pelo ICTI."])
    retriever = HybridRetriever(app_engine, FakeEmbeddings(), RetrievalConfig(top_k=2))
    everything = (await retriever.retrieve(tenant, "reajuste")).hits
    assert len(everything) == 2
    filtered = (await retriever.retrieve(tenant, "reajuste", document_ids=[other])).hits
    assert [h.document_id for h in filtered] == [other]


async def test_search_never_crosses_tenants(
    app_engine: AsyncEngine, new_tenant: Callable[[], uuid.UUID]
) -> None:
    a, b = TenantContext(new_tenant()), TenantContext(new_tenant())
    mine = await _index(app_engine, a, TEXTS)
    theirs = await _index(app_engine, b, TEXTS)
    retriever = HybridRetriever(app_engine, FakeEmbeddings())
    hits = (await retriever.retrieve(b, "reajuste multa foro vigência")).hits
    assert hits and {h.document_id for h in hits} == {theirs}
    # Pedir o documento de outro tenant pelo id não devolve nada.
    assert (await retriever.retrieve(b, "reajuste", document_ids=[mine])).hits == []


class ReverseReranker:
    model = "reverso"

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.seen: list[str] = []

    async def rerank(self, query: str, documents: Sequence[str]) -> list[int]:
        self.seen = list(documents)
        if self.fail:
            raise EmbeddingError("fora do ar", permanent=False)
        return list(range(len(documents)))[::-1]


async def test_reranker_sees_all_candidates_then_cuts_to_top_k(
    app_engine: AsyncEngine, tenant: TenantContext
) -> None:
    await _index(app_engine, tenant, TEXTS)
    config = RetrievalConfig(top_k=2)
    plain = await HybridRetriever(app_engine, FakeEmbeddings()).retrieve(tenant, "reajuste")
    reranker = ReverseReranker()
    result = await HybridRetriever(app_engine, FakeEmbeddings(), config, reranker).retrieve(
        tenant, "reajuste"
    )
    assert result.reranked and len(reranker.seen) == 4
    assert [h.content for h in result.hits] == [h.content for h in plain.hits[::-1][:2]]


async def test_reranker_failure_keeps_rrf_order(
    app_engine: AsyncEngine, tenant: TenantContext
) -> None:
    await _index(app_engine, tenant, TEXTS)
    retriever = HybridRetriever(app_engine, FakeEmbeddings(), reranker=ReverseReranker(fail=True))
    result = await retriever.retrieve(tenant, "índice de reajuste")
    assert not result.reranked
    assert result.hits[0].content == TEXTS[0]
