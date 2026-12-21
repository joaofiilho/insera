"""Adaptador Voyage sobre a API HTTP (sem o SDK: é um único endpoint).

Usa o endpoint síncrono, não a Batch API: o desconto de 33% do batch não consome
a cota gratuita de tokens e a janela de entrega é de horas, o que não cabe na
meta de indexação de um documento.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable, Iterator, Sequence
from typing import Literal

import httpx
from insera_core import EMBEDDING_DIMENSIONS, EmbeddingError

log = logging.getLogger(__name__)

URL = "https://api.voyageai.com/v1/embeddings"
RERANK_URL = "https://api.voyageai.com/v1/rerank"
MAX_INPUTS = 1000
"""Limite da API por requisição."""
_RETRIABLE = {408, 409, 429, 500, 502, 503, 504}


class VoyageEmbeddings:
    def __init__(
        self,
        api_key: str,
        *,
        model: str = "voyage-4",
        dimensions: int = EMBEDDING_DIMENSIONS,
        max_batch_inputs: int = 128,
        max_batch_tokens: int = 100_000,
        max_attempts: int = 6,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """``max_batch_tokens`` é comparado a uma estimativa (~3 caracteres por
        token). Contas sem forma de pagamento têm limite baixo de tokens por
        minuto; nesse caso, reduza este valor."""
        if not api_key:
            raise ValueError("chave da API da Voyage vazia")
        if not 1 <= max_batch_inputs <= MAX_INPUTS:
            raise ValueError(f"max_batch_inputs deve estar entre 1 e {MAX_INPUTS}")
        self._model = model
        self._dimensions = dimensions
        self._max_inputs = max_batch_inputs
        self._max_tokens = max_batch_tokens
        self._max_attempts = max_attempts
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._sleep = sleep

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.aclose()

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for batch in self._batches(texts):
            out.extend(await self._request(batch, "document"))
        return out

    async def embed_query(self, text: str) -> list[float]:
        return (await self._request([text], "query"))[0]

    def _batches(self, texts: Sequence[str]) -> Iterator[list[str]]:
        batch: list[str] = []
        tokens = 0
        for text in texts:
            n = len(text) // 3 + 1
            if batch and (len(batch) >= self._max_inputs or tokens + n > self._max_tokens):
                yield batch
                batch, tokens = [], 0
            batch.append(text)
            tokens += n
        if batch:
            yield batch

    async def _request(
        self, texts: list[str], input_type: Literal["query", "document"]
    ) -> list[list[float]]:
        body = {
            "input": texts,
            "model": self._model,
            "input_type": input_type,
            "output_dimension": self._dimensions,
        }
        response = await _post(
            self._client, URL, body, self._headers, self._max_attempts, self._sleep
        )
        return self._parse(response, len(texts))

    def _parse(self, response: httpx.Response, expected: int) -> list[list[float]]:
        try:
            data = sorted(response.json()["data"], key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in data]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError("resposta inesperada da Voyage", permanent=False) from exc
        if len(vectors) != expected or any(len(v) != self._dimensions for v in vectors):
            raise EmbeddingError(
                "a Voyage devolveu quantidade ou dimensão inesperada", permanent=False
            )
        return vectors


async def _post(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, object],
    headers: dict[str, str],
    max_attempts: int,
    sleep: Callable[[float], Awaitable[None]],
) -> httpx.Response:
    """POST com nova tentativa em falha transitória; devolve só respostas 200."""
    for attempt in range(1, max_attempts + 1):
        response: httpx.Response | None = None
        try:
            response = await client.post(url, json=body, headers=headers)
        except httpx.TransportError as exc:
            error = f"falha de rede ao chamar a Voyage: {type(exc).__name__}"
        else:
            if response.status_code == 200:
                return response
            # O corpo de erro pode ecoar trechos da entrada: não vai para o log.
            error = f"Voyage respondeu HTTP {response.status_code}"
            if response.status_code not in _RETRIABLE:
                raise EmbeddingError(error, permanent=True)
        if attempt == max_attempts:
            break
        delay = _delay(response, attempt)
        log.info("%s; nova tentativa em %.0f s", error, delay)
        await sleep(delay)
    raise EmbeddingError(f"{error} após {max_attempts} tentativas", permanent=False)


class VoyageReranker:
    def __init__(
        self,
        api_key: str,
        *,
        model: str = "rerank-3",
        max_attempts: int = 3,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        """Roda dentro da consulta, por isso insiste menos que a ingestão."""
        if not api_key:
            raise ValueError("chave da API da Voyage vazia")
        self._model = model
        self._max_attempts = max_attempts
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._client = client or httpx.AsyncClient(timeout=10.0)
        self._sleep = sleep

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        await self._client.aclose()

    async def rerank(self, query: str, documents: Sequence[str]) -> list[int]:
        if not documents:
            return []
        body: dict[str, object] = {
            "query": query,
            "documents": list(documents),
            "model": self._model,
        }
        response = await _post(
            self._client, RERANK_URL, body, self._headers, self._max_attempts, self._sleep
        )
        try:
            data = sorted(response.json()["data"], key=lambda d: -d["relevance_score"])
            order = [int(d["index"]) for d in data]
        except (ValueError, KeyError, TypeError) as exc:
            raise EmbeddingError("resposta inesperada da Voyage", permanent=False) from exc
        if sorted(order) != list(range(len(documents))):
            raise EmbeddingError("o reranker não devolveu todos os trechos", permanent=False)
        return order


def _delay(response: httpx.Response | None, attempt: int) -> float:
    """``Retry-After`` quando a API informa; senão, exponencial com jitter até 60 s."""
    if response is not None:
        header = response.headers.get("retry-after", "")
        if header.isdigit():
            return float(header)
    return min(60.0, 2.0**attempt) * (0.8 + 0.4 * random.random())  # noqa: S311
