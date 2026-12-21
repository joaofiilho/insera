"""Loop do worker: reservar, processar, concluir ou reagendar.

Concorrência: um job por vez por processo. Parsing é CPU-bound e o GIL limita o
ganho de threads; escala-se com mais processos, e ``FOR UPDATE SKIP LOCKED``
garante que dois processos nunca peguem o mesmo job.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID

from insera_core import (
    DocumentStatus,
    EmbeddingError,
    Job,
    JobKind,
    JobQueue,
    TenantContext,
)
from insera_db import set_status, tenant_transaction
from insera_ingestion import ParseError
from sqlalchemy.ext.asyncio import AsyncEngine

from insera_worker.pipeline import IngestionPipeline, PermanentJobError

log = logging.getLogger(__name__)

MAX_ERROR_CHARS = 500


def backoff(attempt: int, base: float, rand: Callable[[], float] = random.random) -> timedelta:
    """Backoff exponencial com jitter de ±20%: base, 2×base, 4×base..."""
    jitter = 0.8 + 0.4 * rand()
    return timedelta(seconds=base * 2 ** (attempt - 1) * jitter)


class Worker:
    def __init__(
        self,
        engine: AsyncEngine,
        queue: JobQueue,
        pipeline: IngestionPipeline,
        *,
        max_attempts: int = 3,
        backoff_base_seconds: float = 30.0,
        lease: timedelta = timedelta(minutes=15),
    ) -> None:
        self.engine = engine
        self.queue = queue
        self.pipeline = pipeline
        self.max_attempts = max_attempts
        self.backoff_base = backoff_base_seconds
        self.lease = lease

    async def run_once(self) -> Job | None:
        """Processa no máximo um job. Retorna o job tratado, ou None se a fila estava vazia."""
        job = await self.queue.claim()
        if job is None:
            return None
        try:
            await self.pipeline.run(job)
        except Exception as exc:  # noqa: BLE001 - toda falha precisa ser registrada no job
            await self._handle_failure(job, exc)
        else:
            await self.queue.complete(job)
        return job

    async def _handle_failure(self, job: Job, exc: Exception) -> None:
        message = _readable(exc)
        permanent = isinstance(exc, PermanentJobError) or (
            isinstance(exc, ParseError | EmbeddingError) and exc.permanent
        )
        if permanent or job.attempts >= self.max_attempts:
            log.warning("job falhou", extra={"job_id": job.id, "error": message}, exc_info=exc)
            await self.queue.fail(job, message)
            await self._mark_document(job, DocumentStatus.FAILED, message)
        else:
            delay = backoff(job.attempts, self.backoff_base)
            log.info(
                "job reagendado",
                extra={"job_id": job.id, "attempt": job.attempts, "delay_s": delay.seconds},
                exc_info=exc,
            )
            await self.queue.retry(job, message, delay)
            await self._mark_document(
                job,
                DocumentStatus.PENDING,
                f"tentativa {job.attempts} de {self.max_attempts} falhou: {message}",
            )

    async def _mark_document(self, job: Job, status: DocumentStatus, error: str) -> None:
        # Falha de backfill não invalida um documento que já está indexado.
        if job.kind is not JobKind.INGEST_DOCUMENT:
            return
        raw = job.payload.get("document_id")
        try:
            document_id = UUID(str(raw))
        except ValueError:
            return
        try:
            async with tenant_transaction(self.engine, TenantContext(job.tenant_id)) as conn:
                await set_status(conn, document_id, status, error=error)
        except LookupError:
            pass

    async def run_forever(
        self,
        stop: asyncio.Event,
        *,
        poll_interval: float = 1.0,
        max_idle_interval: float = 10.0,
    ) -> None:
        idle = poll_interval
        last_reap = 0.0
        loop = asyncio.get_running_loop()
        while not stop.is_set():
            if loop.time() - last_reap > 60:
                requeued = await self.queue.requeue_stale(self.lease, self.max_attempts)
                if requeued:
                    log.warning("jobs órfãos devolvidos à fila", extra={"count": requeued})
                last_reap = loop.time()
            try:
                job = await self.run_once()
            except Exception:
                log.exception("erro no loop do worker")
                job = None
            if job is not None:
                idle = poll_interval
                continue
            try:
                await asyncio.wait_for(stop.wait(), timeout=idle)
            except TimeoutError:
                idle = min(idle * 2, max_idle_interval)


def _readable(exc: Exception) -> str:
    text = str(exc) or exc.__class__.__name__
    return text[:MAX_ERROR_CHARS]
