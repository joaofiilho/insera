"""Domínio puro do Insera. Não importa infraestrutura."""

from insera_core.documents import Chunk, ChunkType, Document, DocumentStatus
from insera_core.embeddings import EMBEDDING_DIMENSIONS, EmbeddingError, EmbeddingProvider, Reranker
from insera_core.jobs import Job, JobKind, JobQueue
from insera_core.llm import Completion, LLMError, LLMProvider, LLMUsage, TextDelta
from insera_core.storage import ObjectStore, document_key, tenant_prefix
from insera_core.tenancy import TenantContext

__all__ = [
    "TextDelta",
    "LLMUsage",
    "LLMProvider",
    "LLMError",
    "Completion",
    "EMBEDDING_DIMENSIONS",
    "EmbeddingError",
    "EmbeddingProvider",
    "Chunk",
    "ChunkType",
    "Document",
    "DocumentStatus",
    "Job",
    "JobKind",
    "JobQueue",
    "ObjectStore",
    "Reranker",
    "TenantContext",
    "document_key",
    "tenant_prefix",
]
