"""Ingestão de um documento: baixar, extrair, chunkear, gerar embeddings, gravar.

Duas transações curtas (marcar ``processing``; gravar chunks e marcar
``indexed``) com o trabalho pesado entre elas, fora de transação: parsing de um
contrato longo não pode segurar locks nem conexão do pool.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from insera_core import (
    Chunk,
    DocumentStatus,
    EmbeddingProvider,
    Job,
    JobKind,
    ObjectStore,
    TenantContext,
)
from insera_db import (
    chunks_missing_embedding,
    get_document,
    replace_chunks,
    set_embeddings,
    set_status,
    tenant_transaction,
)
from insera_ingestion import ParseError, PdfParser, StructuralChunker, contextual_text
from insera_storage import CrossTenantKeyError, TenantObjectStore
from sqlalchemy.ext.asyncio import AsyncEngine

log = logging.getLogger(__name__)


class PermanentJobError(Exception):
    """Erro em que nova tentativa não muda o resultado."""


@dataclass(frozen=True, slots=True)
class IngestResult:
    document_id: UUID
    chunks: int
    pages: int
    skipped: bool = False


class IngestionPipeline:
    def __init__(
        self,
        engine: AsyncEngine,
        store: ObjectStore,
        parser: PdfParser,
        chunker: StructuralChunker | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        """Sem ``embedder``, o documento é indexado só para busca lexical."""
        self.engine = engine
        self.store = store
        self.parser = parser
        self.chunker = chunker or StructuralChunker()
        self.embedder = embedder

    async def run(self, job: Job) -> IngestResult:
        if job.kind not in (JobKind.INGEST_DOCUMENT, JobKind.EMBED_DOCUMENT):
            raise PermanentJobError(f"tipo de job não suportado neste worker: {job.kind}")
        try:
            document_id = UUID(str(job.payload["document_id"]))
        except (KeyError, ValueError) as exc:
            raise PermanentJobError(f"payload inválido: {job.payload!r}") from exc
        tenant = TenantContext(job.tenant_id)
        if job.kind is JobKind.EMBED_DOCUMENT:
            return await self._embed_existing(tenant, document_id)

        async with tenant_transaction(self.engine, tenant) as conn:
            document = await get_document(conn, document_id)
            if document is None:
                raise PermanentJobError(f"documento {document_id} não existe neste tenant")
            if document.status in (DocumentStatus.INDEXED, DocumentStatus.DELETING):
                return IngestResult(document_id, 0, document.page_count or 0, skipped=True)
            await set_status(conn, document_id, DocumentStatus.PROCESSING)

        started = time.perf_counter()
        scoped = TenantObjectStore(self.store, tenant)
        with tempfile.TemporaryDirectory(prefix="insera-") as tmp:
            path = Path(tmp) / "document.pdf"
            try:
                await scoped.download(document.storage_key, path)
            except CrossTenantKeyError as exc:
                raise PermanentJobError(str(exc)) from exc
            parsed = await asyncio.to_thread(self.parser.parse, path)
        chunks = await asyncio.to_thread(self.chunker.chunk, parsed)
        if not chunks:
            raise ParseError("nenhum conteúdo indexável no documento", permanent=True)
        vectors = None
        if self.embedder is not None:
            vectors = await self._embed(chunks, document.filename)
        elapsed = time.perf_counter() - started

        async with tenant_transaction(self.engine, tenant) as conn:
            await replace_chunks(
                conn,
                document_id,
                chunks,
                embeddings=vectors,
                embedding_model=self.embedder.model if self.embedder else None,
            )
            await set_status(
                conn,
                document_id,
                DocumentStatus.INDEXED,
                page_count=parsed.page_count,
                metadata={
                    "ingestion": {
                        **parsed.metadata,
                        "chunks": len(chunks),
                        "seconds": round(elapsed, 3),
                    }
                },
            )
        log.info(
            "documento indexado",
            extra={
                "tenant_id": str(tenant.tenant_id),
                "document_id": str(document_id),
                "pages": parsed.page_count,
                "chunks": len(chunks),
                "seconds": round(elapsed, 3),
            },
        )
        return IngestResult(document_id, len(chunks), parsed.page_count)

    async def _embed(self, chunks: Sequence[Chunk], filename: str) -> list[list[float]]:
        assert self.embedder is not None
        return await self.embedder.embed_documents([contextual_text(c, filename) for c in chunks])

    async def _embed_existing(self, tenant: TenantContext, document_id: UUID) -> IngestResult:
        """Backfill: só os chunks sem vetor do modelo atual; não mexe no status."""
        if self.embedder is None:
            raise PermanentJobError("worker sem provedor de embeddings configurado")
        async with tenant_transaction(self.engine, tenant) as conn:
            document = await get_document(conn, document_id)
            if document is None:
                raise PermanentJobError(f"documento {document_id} não existe neste tenant")
            pending = await chunks_missing_embedding(conn, document_id, self.embedder.model)
        if not pending:
            return IngestResult(document_id, 0, document.page_count or 0, skipped=True)
        vectors = await self._embed([p.chunk for p in pending], document.filename)
        async with tenant_transaction(self.engine, tenant) as conn:
            await set_embeddings(
                conn,
                [(p.id, v) for p, v in zip(pending, vectors, strict=True)],
                self.embedder.model,
            )
        return IngestResult(document_id, len(pending), document.page_count or 0)
