"""``POST /v1/query``: resposta citada em streaming (Server-Sent Events).

Eventos: ``sources`` (trechos enviados ao modelo), ``delta`` (texto), ``done``
(estado final e citações válidas) ou ``error``. Como as citações só podem ser
conferidas no fim, o cliente precisa olhar o ``status`` de ``done``.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from insera_core import EmbeddingError, LLMError
from insera_db import QueryLog, insert_query_log, tenant_transaction
from insera_rag import PROMPT_VERSION, Answer, Answerer, Delta, Excerpt, Sources
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncEngine

from insera_api.auth import Principal, require_scope

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/query", tags=["query"])

Querier = Annotated[Principal, Depends(require_scope("query"))]


class QueryIn(BaseModel):
    question: str = Field(max_length=2000)
    document_ids: list[UUID] | None = Field(default=None, min_length=1, max_length=50)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("pergunta vazia")
        return value.strip()


def _event(name: str, data: dict[str, Any]) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _source(e: Excerpt) -> dict[str, Any]:
    h = e.hit
    return {
        "n": e.number,
        "chunk_id": str(h.chunk_id),
        "document_id": str(h.document_id),
        "filename": h.filename,
        "page_start": h.page_start,
        "page_end": h.page_end,
        "section": list(h.section_path),
    }


def _log(
    query_id: UUID, body: QueryIn, principal: Principal, state: str, answer: Answer | None
) -> QueryLog:
    if answer is None:
        return QueryLog(query_id, body.question, state, PROMPT_VERSION, principal.api_key_id)
    return QueryLog(
        query_id,
        body.question,
        state,
        PROMPT_VERSION,
        principal.api_key_id,
        answer=answer.text,
        queries=answer.queries,
        cited_chunk_ids=[e.hit.chunk_id for e in answer.cited],
        retrieved=[
            {
                "chunk_id": str(e.hit.chunk_id),
                "score": e.hit.score,
                "vector_rank": e.hit.vector_rank,
                "lexical_rank": e.hit.lexical_rank,
            }
            for e in answer.excerpts
        ],
        latency_ms=answer.latency_ms,
        input_tokens=answer.usage.input_tokens + answer.usage.cache_write_tokens,
        output_tokens=answer.usage.output_tokens,
        cached_tokens=answer.usage.cache_read_tokens,
        cost_usd=round(answer.cost_usd, 6),
        model=answer.model,
    )


async def _stream(
    engine: AsyncEngine, answerer: Answerer, body: QueryIn, principal: Principal
) -> AsyncIterator[str]:
    query_id = uuid.uuid4()
    state, answer = "aborted", None
    try:
        async for event in answerer.answer(
            principal.tenant, body.question, document_ids=body.document_ids
        ):
            if isinstance(event, Sources):
                yield _event("sources", {"sources": [_source(e) for e in event.excerpts]})
            elif isinstance(event, Delta):
                yield _event("delta", {"text": event.text})
            else:
                answer, state = event, event.status.value
                yield _event(
                    "done",
                    {
                        "query_id": str(query_id),
                        "status": state,
                        "citations": [_source(e) for e in event.cited],
                        "invalid_citations": list(event.invalid_markers),
                        "latency_ms": event.latency_ms,
                    },
                )
    except (LLMError, EmbeddingError) as exc:
        state = "error"
        log.warning("consulta falhou: %s", exc, extra={"query_id": str(query_id)})
        yield _event("error", {"query_id": str(query_id), "message": "falha ao gerar a resposta"})
    finally:
        # Cliente que desconecta cancela o gerador; o registro (e o custo) não pode
        # se perder por isso.
        with anyio.CancelScope(shield=True):
            try:
                async with tenant_transaction(engine, principal.tenant) as conn:
                    await insert_query_log(conn, _log(query_id, body, principal, state, answer))
            except Exception:
                log.exception("falha ao registrar a consulta", extra={"query_id": str(query_id)})


@router.post("", response_class=StreamingResponse)
async def query(request: Request, body: QueryIn, principal: Querier) -> StreamingResponse:
    answerer: Answerer | None = request.app.state.answerer
    if answerer is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "consulta não configurada")
    return StreamingResponse(
        _stream(request.app.state.engine, answerer, body, principal),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
