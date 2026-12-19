"""Fila de jobs em Postgres (ADR 0002).

A reserva usa ``insera_claim_next_job()`` (SECURITY DEFINER, ``FOR UPDATE SKIP
LOCKED``), que enxerga jobs de todos os tenants. Depois da reserva, toda escrita
no job acontece dentro de ``tenant_transaction`` com o tenant do job, sob RLS.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from insera_core import Job, JobKind, TenantContext
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from insera_db.session import tenant_transaction


async def enqueue(conn: AsyncConnection, kind: JobKind, payload: dict[str, Any]) -> int:
    """Enfileira um job no tenant da transação corrente."""
    job_id = (
        await conn.execute(
            text(
                "INSERT INTO jobs (tenant_id, kind, payload)"
                " VALUES (insera_current_tenant(), :kind, CAST(:payload AS jsonb))"
                " RETURNING id"
            ),
            {"kind": kind.value, "payload": json.dumps(payload)},
        )
    ).scalar_one()
    return int(job_id)


class PostgresJobQueue:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def claim(self) -> Job | None:
        async with self._engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT job_id, tenant_id, kind, payload, attempts"
                        " FROM insera_claim_next_job()"
                    )
                )
            ).one_or_none()
        if row is None or row.job_id is None:
            return None
        return Job(
            id=row.job_id,
            tenant_id=row.tenant_id,
            kind=JobKind(row.kind),
            payload=row.payload,
            attempts=row.attempts,
        )

    async def _update(self, job: Job, sql: str, params: dict[str, Any]) -> None:
        async with tenant_transaction(self._engine, TenantContext(job.tenant_id)) as conn:
            result = await conn.execute(text(sql), {"id": job.id, **params})
            if result.rowcount != 1:
                raise LookupError(f"job {job.id} não encontrado no tenant {job.tenant_id}")

    async def complete(self, job: Job) -> None:
        await self._update(
            job,
            "UPDATE jobs SET status = 'done', locked_at = NULL, last_error = NULL WHERE id = :id",
            {},
        )

    async def retry(self, job: Job, error: str, delay: timedelta) -> None:
        await self._update(
            job,
            "UPDATE jobs SET status = 'queued', locked_at = NULL, last_error = :err,"
            " run_after = now() + :delay WHERE id = :id",
            {"err": error, "delay": delay},
        )

    async def fail(self, job: Job, error: str) -> None:
        await self._update(
            job,
            "UPDATE jobs SET status = 'failed', locked_at = NULL, last_error = :err WHERE id = :id",
            {"err": error},
        )

    async def requeue_stale(self, lease: timedelta, max_attempts: int) -> int:
        async with self._engine.begin() as conn:
            n = (
                await conn.execute(
                    text("SELECT insera_requeue_stale_jobs(:lease, :max)"),
                    {"lease": lease, "max": max_attempts},
                )
            ).scalar_one()
        return int(n)
