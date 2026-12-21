"""Worker: fluxo completo, retry com backoff, falhas permanentes e isolamento."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from insera_api.admin import backfill_embeddings
from insera_core import EmbeddingError, TenantContext
from insera_db import PostgresJobQueue, tenant_transaction
from insera_ingestion import ParsedDocument, PlumberPdfParser, StructuralChunker, TesseractOcr
from insera_storage import MemoryObjectStore
from insera_testing import DatabaseUnderTest, FakeEmbeddings, contracts, owner_connect
from insera_worker import IngestionPipeline, Worker, backoff
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.usefixtures("empty_queue")


class FlakyParser:
    """Falha ``failures`` vezes com erro transitório e depois delega ao parser real."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0
        self.real = PlumberPdfParser()

    def parse(self, path: Path) -> ParsedDocument:
        self.calls += 1
        if self.calls <= self.failures:
            raise ConnectionError("falha transitória simulada")
        return self.real.parse(path)


def _worker(engine: AsyncEngine, store: MemoryObjectStore, parser: Any = None) -> Worker:
    pipeline = IngestionPipeline(engine, store, parser or PlumberPdfParser(TesseractOcr()))
    return Worker(engine, PostgresJobQueue(engine), pipeline, backoff_base_seconds=30)


async def _upload(client: httpx.AsyncClient, key: Any, pdf: Path) -> str:
    r = await client.post(
        "/v1/documents",
        files={"file": (pdf.name, await asyncio.to_thread(pdf.read_bytes), "application/pdf")},
        headers=key.headers,
    )
    assert r.status_code == 202, r.text
    return str(r.json()["id"])


def _job(database: DatabaseUnderTest, document_id: str) -> dict[str, Any]:
    with owner_connect(database) as conn:
        row = conn.execute(
            "SELECT status, attempts, last_error, run_after > now() AS delayed,"
            " extract(epoch FROM run_after - now()) AS delay_s"
            " FROM jobs WHERE payload->>'document_id' = %s",
            (document_id,),
        ).fetchone()
    assert row is not None
    return dict(zip(("status", "attempts", "last_error", "delayed", "delay_s"), row, strict=True))


def _make_ready(database: DatabaseUnderTest) -> None:
    with owner_connect(database) as conn:
        conn.execute("UPDATE jobs SET run_after = now() WHERE status = 'queued'")


async def test_upload_to_indexed_end_to_end(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
) -> None:
    acme, beta = make_key(), make_key()
    pdf = contracts.servicos(tmp_path)
    doc_id = await _upload(client, acme, pdf)

    worker = _worker(app_engine, store)
    assert await worker.run_once() is not None
    assert await worker.run_once() is None  # fila vazia

    doc = (await client.get(f"/v1/documents/{doc_id}", headers=acme.headers)).json()
    assert doc["status"] == "indexed", doc
    assert doc["page_count"] == 4
    assert _job(database, doc_id)["status"] == "done"

    expected = StructuralChunker().chunk(PlumberPdfParser().parse(pdf))
    async with tenant_transaction(app_engine, TenantContext(acme.tenant_id)) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT ordinal, page_start, page_end, section_path, chunk_type, content"
                    " FROM chunks WHERE document_id = :d ORDER BY ordinal"
                ),
                {"d": doc_id},
            )
        ).all()
        hit = (
            await conn.execute(
                text(
                    "SELECT page_start, section_path FROM chunks"
                    " WHERE tsv @@ websearch_to_tsquery('portuguese', unaccent_immutable(:q))"
                ),
                {"q": "multa rescisoria"},
            )
        ).all()
        meta = (
            await conn.execute(text("SELECT metadata FROM documents WHERE id = :d"), {"d": doc_id})
        ).scalar_one()
    assert [(r.ordinal, r.page_start, r.page_end, r.content) for r in rows] == [
        (c.ordinal, c.page_start, c.page_end, c.content) for c in expected
    ]
    assert len(hit) == 1
    assert hit[0].section_path[-1] == "CLÁUSULA SEXTA – DA RESCISÃO"
    assert meta["ingestion"]["chunks"] == len(expected)
    assert meta["ingestion"]["parser"] == "pdfplumber-3"

    # Outro tenant não enxerga os chunks.
    async with tenant_transaction(app_engine, TenantContext(beta.tenant_id)) as conn:
        assert (await conn.execute(text("SELECT count(*) FROM chunks"))).scalar_one() == 0


async def test_transient_failure_is_retried_with_backoff_then_succeeds(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
) -> None:
    acme = make_key()
    doc_id = await _upload(client, acme, contracts.aditivo(tmp_path))
    parser = FlakyParser(failures=2)
    worker = _worker(app_engine, store, parser)

    await worker.run_once()
    job = _job(database, doc_id)
    assert (job["status"], job["attempts"], job["delayed"]) == ("queued", 1, True)
    assert 24 <= job["delay_s"] <= 36  # 30 s ± 20%
    assert "falha transitória" in job["last_error"]
    doc = (await client.get(f"/v1/documents/{doc_id}", headers=acme.headers)).json()
    assert doc["status"] == "pending"
    assert doc["error"].startswith("tentativa 1 de 3 falhou")

    assert await worker.run_once() is None  # ainda no backoff
    _make_ready(database)
    await worker.run_once()
    job = _job(database, doc_id)
    assert (job["attempts"], job["delayed"]) == (2, True)
    assert 48 <= job["delay_s"] <= 72  # 60 s ± 20%

    _make_ready(database)
    await worker.run_once()
    assert _job(database, doc_id)["status"] == "done"
    doc = (await client.get(f"/v1/documents/{doc_id}", headers=acme.headers)).json()
    assert (doc["status"], doc["error"]) == ("indexed", None)


async def test_gives_up_after_max_attempts(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
) -> None:
    acme = make_key()
    doc_id = await _upload(client, acme, contracts.aditivo(tmp_path))
    worker = _worker(app_engine, store, FlakyParser(failures=99))
    for _ in range(3):
        _make_ready(database)
        await worker.run_once()
    job = _job(database, doc_id)
    assert (job["status"], job["attempts"]) == ("failed", 3)
    doc = (await client.get(f"/v1/documents/{doc_id}", headers=acme.headers)).json()
    assert doc["status"] == "failed"
    assert doc["error"] == "falha transitória simulada"


async def test_corrupted_pdf_fails_without_retry(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
) -> None:
    acme = make_key()
    r = await client.post(
        "/v1/documents",
        files={"file": ("ruim.pdf", b"%PDF-1.4\nquebrado", "application/pdf")},
        headers=acme.headers,
    )
    doc_id = r.json()["id"]
    await _worker(app_engine, store).run_once()
    assert (_job(database, doc_id)["status"], _job(database, doc_id)["attempts"]) == ("failed", 1)
    doc = (await client.get(f"/v1/documents/{doc_id}", headers=acme.headers)).json()
    assert doc["status"] == "failed"
    assert "PDF inválido" in doc["error"]


async def test_storage_key_of_other_tenant_is_refused(
    new_tenant: Callable[[], uuid.UUID],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
) -> None:
    """Documento corrompido apontando para blob de outro tenant: o worker recusa."""
    victim, attacker = new_tenant(), new_tenant()
    sha = "a" * 64
    victim_key = f"tenants/{victim}/documents/{uuid.uuid4()}/{sha}"
    store.objects[victim_key] = contracts.aditivo(tmp_path).read_bytes()
    doc_id = uuid.uuid4()
    with owner_connect(database) as conn:
        conn.execute(
            "INSERT INTO documents (id, tenant_id, filename, mime_type, sha256, storage_key)"
            " VALUES (%s, %s, 'x.pdf', 'application/pdf', %s, %s)",
            (doc_id, attacker, sha, victim_key),
        )
        conn.execute(
            "INSERT INTO jobs (tenant_id, kind, payload) VALUES (%s, 'ingest_document', %s)",
            (attacker, f'{{"document_id": "{doc_id}"}}'),
        )
    await _worker(app_engine, store).run_once()
    job = _job(database, str(doc_id))
    assert job["status"] == "failed"
    assert "chave fora do tenant" in job["last_error"]
    with owner_connect(database) as conn:
        assert conn.execute(
            "SELECT count(*) FROM chunks WHERE tenant_id = %s", (attacker,)
        ).fetchone() == (0,)


async def test_job_for_document_of_other_tenant_fails(
    new_tenant: Callable[[], uuid.UUID],
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    store: MemoryObjectStore,
) -> None:
    """Job do tenant B com document_id do tenant A: RLS esconde o documento."""
    a, b = new_tenant(), new_tenant()
    doc_id = uuid.uuid4()
    with owner_connect(database) as conn:
        conn.execute(
            "INSERT INTO documents (id, tenant_id, filename, mime_type, sha256, storage_key)"
            " VALUES (%s, %s, 'x.pdf', 'application/pdf', %s, 'k')",
            (doc_id, a, "b" * 64),
        )
        conn.execute(
            "INSERT INTO jobs (tenant_id, kind, payload) VALUES (%s, 'ingest_document', %s)",
            (b, f'{{"document_id": "{doc_id}"}}'),
        )
    await _worker(app_engine, store).run_once()
    job = _job(database, str(doc_id))
    assert job["status"] == "failed"
    assert "não existe neste tenant" in job["last_error"]
    with owner_connect(database) as conn:
        assert conn.execute("SELECT status FROM documents WHERE id = %s", (doc_id,)).fetchone() == (
            "pending",
        )


async def test_stale_running_jobs_are_requeued_or_failed(
    new_tenant: Callable[[], uuid.UUID], app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    tenant = new_tenant()
    docs = [uuid.uuid4() for _ in range(3)]
    with owner_connect(database) as conn:
        for doc, (attempts, age) in zip(
            docs, ((1, "20 minutes"), (3, "20 minutes"), (1, "2 minutes")), strict=True
        ):
            conn.execute(
                "INSERT INTO documents (id, tenant_id, filename, mime_type, sha256, storage_key,"
                " status) VALUES (%s, %s, 'x.pdf', 'application/pdf', %s, 'k', 'processing')",
                (doc, tenant, doc.hex * 2),
            )
            conn.execute(
                "INSERT INTO jobs (tenant_id, kind, payload, status, attempts, locked_at)"
                " VALUES (%s, 'ingest_document', %s, 'running', %s, now() - %s::interval)",
                (tenant, f'{{"document_id": "{doc}"}}', attempts, age),
            )
    queue = PostgresJobQueue(app_engine)
    assert await queue.requeue_stale(timedelta(minutes=15), max_attempts=3) == 2
    with owner_connect(database) as conn:
        jobs = conn.execute(
            "SELECT attempts, status, locked_at IS NULL FROM jobs ORDER BY id"
        ).fetchall()
        statuses = [
            conn.execute("SELECT status FROM documents WHERE id = %s", (d,)).fetchone()
            for d in docs
        ]
    assert jobs == [(1, "queued", True), (3, "failed", True), (1, "running", False)]
    assert statuses == [("pending",), ("failed",), ("processing",)]


async def test_claim_skips_rows_locked_by_another_worker(
    new_tenant: Callable[[], uuid.UUID], app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    tenant = new_tenant()
    with owner_connect(database) as conn:
        ids = [
            conn.execute(
                "INSERT INTO jobs (tenant_id, kind, payload)"
                " VALUES (%s, 'ingest_document', '{}') RETURNING id",
                (tenant,),
            ).fetchone()[0]  # type: ignore[index]
            for _ in range(2)
        ]
    queue = PostgresJobQueue(app_engine)
    with owner_connect(database) as other_worker:
        other_worker.autocommit = False
        other_worker.execute("SELECT id FROM jobs WHERE id = %s FOR UPDATE", (ids[0],))
        job = await queue.claim()
        assert job is not None and job.id == ids[1]
        assert job.tenant_id == tenant
        other_worker.rollback()
    second = await queue.claim()
    assert second is not None and second.id == ids[0]
    assert await queue.claim() is None


async def test_concurrent_claims_never_return_the_same_job(
    new_tenant: Callable[[], uuid.UUID], app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    tenant = new_tenant()
    with owner_connect(database) as conn:
        for _ in range(5):
            conn.execute(
                "INSERT INTO jobs (tenant_id, kind, payload) VALUES (%s, 'ingest_document', '{}')",
                (tenant,),
            )
    queue = PostgresJobQueue(app_engine)
    jobs = await asyncio.gather(*(queue.claim() for _ in range(7)))
    claimed = [j.id for j in jobs if j is not None]
    assert len(claimed) == 5
    assert len(set(claimed)) == 5


def test_backoff_is_exponential_with_bounded_jitter() -> None:
    assert backoff(1, 30, rand=lambda: 0.5) == timedelta(seconds=30)
    assert backoff(2, 30, rand=lambda: 0.5) == timedelta(seconds=60)
    assert backoff(3, 30, rand=lambda: 0.0) == timedelta(seconds=96)
    assert backoff(3, 30, rand=lambda: 1.0) == timedelta(seconds=144)


# Embeddings -----------------------------------------------------------------


class BrokenEmbeddings(FakeEmbeddings):
    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        raise EmbeddingError("Voyage respondeu HTTP 401", permanent=True)


def _embedding_state(database: DatabaseUnderTest, document_id: str) -> tuple[str, int, int]:
    with owner_connect(database) as conn:
        row = conn.execute(
            "SELECT d.status, count(c.id), count(c.embedding) FROM documents d"
            " LEFT JOIN chunks c ON c.tenant_id = d.tenant_id AND c.document_id = d.id"
            " WHERE d.id = %s GROUP BY d.status",
            (document_id,),
        ).fetchone()
    assert row is not None
    status, total, embedded = row
    return str(status), int(str(total)), int(str(embedded))


def _embed_worker(engine: AsyncEngine, store: MemoryObjectStore, embedder: Any) -> Worker:
    pipeline = IngestionPipeline(engine, store, PlumberPdfParser(), embedder=embedder)
    return Worker(engine, PostgresJobQueue(engine), pipeline)


async def _drain(worker: Worker) -> None:
    while await worker.run_once() is not None:
        pass


async def test_ingestion_embeds_with_context_header(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
) -> None:
    pdf = contracts.servicos(tmp_path)
    document_id = await _upload(client, make_key(), pdf)
    embedder = FakeEmbeddings()
    await _embed_worker(app_engine, store, embedder).run_once()
    status, total, embedded = _embedding_state(database, document_id)
    assert status == "indexed" and total == embedded > 0
    assert embedder.document_calls[0][0].startswith("Documento: servicos.pdf")


async def test_backfill_job_fills_vectors_and_failure_keeps_document_indexed(
    client: httpx.AsyncClient,
    make_key: Callable[..., Any],
    store: MemoryObjectStore,
    app_engine: AsyncEngine,
    database: DatabaseUnderTest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf = contracts.servicos(tmp_path)
    key = make_key()
    document_id = await _upload(client, key, pdf)
    await _embed_worker(app_engine, store, None).run_once()
    assert _embedding_state(database, document_id)[2] == 0

    monkeypatch.setenv("INSERA_DATABASE_OWNER_URL", database.owner_url)
    backfill_embeddings("fake-embed")
    backfill_embeddings("fake-embed")  # não duplica job já na fila
    # O backfill é global: documentos de outros testes também entram na fila.
    await _drain(_embed_worker(app_engine, store, BrokenEmbeddings()))
    assert _embedding_state(database, document_id)[0::2] == ("indexed", 0)

    backfill_embeddings("fake-embed")
    await _drain(_embed_worker(app_engine, store, FakeEmbeddings()))
    status, total, embedded = _embedding_state(database, document_id)
    assert status == "indexed" and total == embedded > 0
