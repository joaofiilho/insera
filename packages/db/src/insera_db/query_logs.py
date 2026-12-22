"""Registro de consultas, no tenant da transação corrente."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True, slots=True)
class QueryLog:
    id: UUID
    question: str
    status: str
    prompt_version: str
    api_key_id: UUID | None = None
    answer: str | None = None
    queries: Sequence[str] = ()
    cited_chunk_ids: Sequence[UUID] = ()
    retrieved: Sequence[Mapping[str, Any]] = ()
    latency_ms: Mapping[str, float] = field(default_factory=dict)
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cost_usd: float | None = None
    model: str | None = None


async def insert_query_log(conn: AsyncConnection, log: QueryLog) -> None:
    await conn.execute(
        text(
            "INSERT INTO query_logs (id, tenant_id, question, status, prompt_version,"
            " api_key_id, answer, queries, cited_chunk_ids, retrieved, latency_ms,"
            " input_tokens, output_tokens, cached_tokens, cost_usd, model)"
            " VALUES (:id, insera_current_tenant(), :question, :status, :prompt_version,"
            " :api_key_id, :answer, :queries, :cited, CAST(:retrieved AS jsonb),"
            " CAST(:latency AS jsonb), :input_tokens, :output_tokens, :cached_tokens,"
            " :cost_usd, :model)"
        ),
        {
            "id": log.id,
            "question": log.question,
            "status": log.status,
            "prompt_version": log.prompt_version,
            "api_key_id": log.api_key_id,
            "answer": log.answer,
            "queries": list(log.queries),
            "cited": list(log.cited_chunk_ids),
            "retrieved": json.dumps(list(log.retrieved)),
            "latency": json.dumps(dict(log.latency_ms)),
            "input_tokens": log.input_tokens,
            "output_tokens": log.output_tokens,
            "cached_tokens": log.cached_tokens,
            "cost_usd": log.cost_usd,
            "model": log.model,
        },
    )
