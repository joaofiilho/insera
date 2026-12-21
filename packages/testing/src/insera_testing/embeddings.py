"""Embedder determinístico para testes: saco de palavras com hashing.

Não mede qualidade semântica e nunca deve ser usado para medir o gate.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence

from insera_core import EMBEDDING_DIMENSIONS


class FakeEmbeddings:
    def __init__(self, model: str = "fake-embed") -> None:
        self._model = model
        self.document_calls: list[list[str]] = []

    @property
    def model(self) -> str:
        return self._model

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        self.document_calls.append(list(texts))
        return [_vector(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return _vector(text)


def _vector(text: str) -> list[float]:
    values = [0.0] * EMBEDDING_DIMENSIONS
    for word in re.findall(r"\w+", text.lower()):
        index = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4]) % EMBEDDING_DIMENSIONS
        values[index] += 1.0
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]
