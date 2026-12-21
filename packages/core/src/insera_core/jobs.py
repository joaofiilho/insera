"""Contrato da fila de jobs. O backend do MVP é Postgres (ADR 0002)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID


class JobKind(StrEnum):
    INGEST_DOCUMENT = "ingest_document"
    DELETE_DOCUMENT = "delete_document"
    EMBED_DOCUMENT = "embed_document"
    """Preenche ou troca embeddings de um documento já indexado."""


@dataclass(frozen=True, slots=True)
class Job:
    id: int
    tenant_id: UUID
    kind: JobKind
    payload: dict[str, Any]
    attempts: int


class JobQueue(Protocol):
    """Fila consumida pelo worker.

    ``claim`` reserva um job de qualquer tenant. Todo o resto acontece dentro do
    tenant do job, então o backend aplica o isolamento normalmente.
    """

    async def claim(self) -> Job | None: ...

    async def complete(self, job: Job) -> None: ...

    async def retry(self, job: Job, error: str, delay: timedelta) -> None: ...

    async def fail(self, job: Job, error: str) -> None: ...

    async def requeue_stale(self, lease: timedelta, max_attempts: int) -> int: ...
