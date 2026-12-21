"""Contrato de geração de embeddings. O adaptador concreto é montado nos apps."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

EMBEDDING_DIMENSIONS = 1024
"""Dimensão da coluna ``chunks.embedding`` (halfvec). Mudar exige migração."""


class EmbeddingError(Exception):
    """Falha ao gerar embeddings.

    ``permanent`` indica que repetir não adianta (chave inválida, requisição
    malformada).
    """

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


class EmbeddingProvider(Protocol):
    """Documentos e perguntas têm métodos separados porque o modelo os trata de
    forma assimétrica."""

    @property
    def model(self) -> str: ...

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    """Reordena trechos já recuperados olhando pergunta e trecho juntos."""

    @property
    def model(self) -> str: ...

    async def rerank(self, query: str, documents: Sequence[str]) -> list[int]:
        """Índices de ``documents``, do mais ao menos relevante."""
        ...
