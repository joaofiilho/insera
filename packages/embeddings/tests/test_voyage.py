"""Adaptador Voyage contra um transporte HTTP simulado."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from insera_core import EMBEDDING_DIMENSIONS, EmbeddingError
from insera_embeddings import VoyageEmbeddings, VoyageReranker


def _ok(request: httpx.Request) -> httpx.Response:
    texts = json.loads(request.content)["input"]
    # Fora de ordem de propósito: o adaptador precisa respeitar o índice.
    data = [
        {"index": i, "embedding": [float(len(t))] * EMBEDDING_DIMENSIONS}
        for i, t in enumerate(texts)
    ]
    return httpx.Response(200, json={"data": data[::-1]})


def _adapter(handler: Any, **kwargs: Any) -> tuple[VoyageEmbeddings, list[float]]:
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return VoyageEmbeddings("test-key", client=client, sleep=sleep, **kwargs), waits


async def test_batches_and_keeps_order() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _ok(request)

    adapter, _ = _adapter(handler, max_batch_inputs=2)
    vectors = await adapter.embed_documents(["a", "bb", "ccc"])
    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0]
    assert [len(b["input"]) for b in bodies] == [2, 1]
    assert {b["input_type"] for b in bodies} == {"document"}
    assert bodies[0]["output_dimension"] == 1024

    await adapter.embed_query("pergunta")
    assert bodies[-1]["input_type"] == "query"


async def test_batches_respect_token_budget() -> None:
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(len(json.loads(request.content)["input"]))
        return _ok(request)

    adapter, _ = _adapter(handler, max_batch_tokens=1000)
    await adapter.embed_documents(["x" * 1500] * 3)  # ~501 tokens estimados cada
    assert sizes == [1, 1, 1]


async def test_rate_limit_waits_retry_after() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": "7"})
        return _ok(request)

    adapter, waits = _adapter(handler)
    assert len(await adapter.embed_documents(["a"])) == 1
    assert waits == [7.0]


@pytest.mark.parametrize(("status", "permanent"), [(401, True), (400, True), (503, False)])
async def test_errors(status: int, permanent: bool) -> None:
    adapter, _ = _adapter(lambda r: httpx.Response(status, text="eco do conteúdo"), max_attempts=2)
    with pytest.raises(EmbeddingError) as caught:
        await adapter.embed_documents(["texto sigiloso"])
    assert caught.value.permanent is permanent
    assert "eco" not in str(caught.value)


async def test_wrong_dimension_is_rejected() -> None:
    adapter, _ = _adapter(
        lambda r: httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})
    )
    with pytest.raises(EmbeddingError):
        await adapter.embed_query("a")


def _reranker(handler: Any) -> VoyageReranker:
    async def sleep(_: float) -> None:
        return None

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return VoyageReranker("test-key", client=client, sleep=sleep)


async def test_rerank_orders_by_score() -> None:
    data = [{"index": i, "relevance_score": s} for i, s in enumerate([0.1, 0.9, 0.5])]
    reranker = _reranker(lambda r: httpx.Response(200, json={"data": data}))
    assert await reranker.rerank("q", ["a", "b", "c"]) == [1, 2, 0]
    assert await reranker.rerank("q", []) == []


async def test_rerank_rejects_partial_answer() -> None:
    data = [{"index": 0, "relevance_score": 1.0}]
    reranker = _reranker(lambda r: httpx.Response(200, json={"data": data}))
    with pytest.raises(EmbeddingError):
        await reranker.rerank("q", ["a", "b"])
