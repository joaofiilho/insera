"""Da pergunta à resposta citada: plano, busca, contexto, geração e validação."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from insera_core import Completion, LLMProvider, LLMUsage, TenantContext, TextDelta
from insera_db import SearchHit
from insera_retrieval import HybridRetriever

from insera_rag.citations import check_citations, is_refusal
from insera_rag.context import Excerpt, build_context, interleave, render_prompt
from insera_rag.planner import QueryPlanner
from insera_rag.prompts import ANSWER_SYSTEM, NO_ANSWER


class AnswerStatus(StrEnum):
    ANSWERED = "answered"
    NO_ANSWER = "no_answer"
    INVALID_CITATIONS = "invalid_citations"
    """Citou trecho inexistente, ou afirmou sem citar."""
    BLOCKED = "blocked"
    """O classificador de segurança do provedor recusou."""
    TRUNCATED = "truncated"


@dataclass(frozen=True, slots=True)
class Sources:
    excerpts: list[Excerpt]


@dataclass(frozen=True, slots=True)
class Delta:
    text: str


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    status: AnswerStatus
    excerpts: list[Excerpt]
    cited: list[Excerpt]
    invalid_markers: tuple[str, ...]
    queries: list[str]
    model: str | None
    usage: LLMUsage
    """Soma do planejador e da geração."""
    cost_usd: float
    latency_ms: dict[str, float]


class Answerer:
    def __init__(
        self,
        retriever: HybridRetriever,
        llm: LLMProvider,
        planner: QueryPlanner | None = None,
        *,
        max_excerpts: int = 20,
        max_context_chars: int = 30_000,
        max_tokens: int = 8_000,
    ) -> None:
        """``max_excerpts`` vale para perguntas decompostas; uma pergunta simples
        fica no ``top_k`` do retriever, o mesmo medido no gate do M2."""
        self.retriever = retriever
        self.llm = llm
        self.planner = planner
        self.max_excerpts = max_excerpts
        self.max_context_chars = max_context_chars
        self.max_tokens = max_tokens

    async def _retrieve(
        self,
        tenant: TenantContext,
        queries: Sequence[str],
        document_ids: Sequence[UUID] | None,
    ) -> list[SearchHit]:
        results = await asyncio.gather(
            *(self.retriever.retrieve(tenant, q, document_ids=document_ids) for q in queries)
        )
        limit = self.retriever.config.top_k
        if len(queries) > 1:
            limit = max(limit, self.max_excerpts)
        return interleave([r.hits for r in results], limit)

    async def answer(
        self,
        tenant: TenantContext,
        question: str,
        *,
        document_ids: Sequence[UUID] | None = None,
    ) -> AsyncIterator[Sources | Delta | Answer]:
        """Emite as fontes, o texto em pedaços e, por último, o ``Answer``.

        As citações só podem ser validadas no fim: quem exibe o streaming precisa
        olhar o ``status`` final.
        """
        started = time.perf_counter()
        extra: list[str] = []
        plan: Completion | None = None
        if self.planner is not None:
            extra, plan = await self.planner.plan(question)
        planned = time.perf_counter()
        queries = [question, *extra]
        hits = await self._retrieve(tenant, queries, document_ids)
        excerpts = build_context(hits, self.max_context_chars)
        retrieved = time.perf_counter()
        yield Sources(excerpts)

        completion: Completion | None = None
        first_token: float | None = None
        parts: list[str] = []
        if excerpts:
            async for event in self.llm.stream(
                system=ANSWER_SYSTEM,
                prompt=render_prompt(question, excerpts),
                max_tokens=self.max_tokens,
            ):
                if isinstance(event, TextDelta):
                    first_token = first_token or time.perf_counter()
                    parts.append(event.text)
                    yield Delta(event.text)
                else:
                    completion = event
        else:
            parts = [NO_ANSWER]
            yield Delta(NO_ANSWER)
        done = time.perf_counter()

        text = completion.text if completion else "".join(parts)
        check = check_citations(text, len(excerpts))
        stop = completion.stop_reason if completion else "end_turn"
        if stop == "refusal":
            status = AnswerStatus.BLOCKED
        elif stop != "end_turn":
            status = AnswerStatus.TRUNCATED
        elif check.invalid:
            status = AnswerStatus.INVALID_CITATIONS
        elif is_refusal(text):
            status = AnswerStatus.NO_ANSWER
        elif check.cited:
            status = AnswerStatus.ANSWERED
        else:
            status = AnswerStatus.INVALID_CITATIONS

        calls = [c for c in (plan, completion) if c is not None]
        latency = {
            "plan": (planned - started) * 1000,
            "retrieve": (retrieved - planned) * 1000,
            "generate": (done - retrieved) * 1000,
            "total": (done - started) * 1000,
        }
        if first_token is not None:
            latency["first_token"] = (first_token - started) * 1000
        yield Answer(
            text=text,
            status=status,
            excerpts=excerpts,
            cited=[excerpts[n - 1] for n in check.cited],
            invalid_markers=check.invalid,
            queries=queries,
            model=completion.model if completion else None,
            usage=LLMUsage(
                sum(c.usage.input_tokens for c in calls),
                sum(c.usage.output_tokens for c in calls),
                sum(c.usage.cache_read_tokens for c in calls),
                sum(c.usage.cache_write_tokens for c in calls),
            ),
            cost_usd=sum(c.cost_usd for c in calls),
            latency_ms={k: round(v, 1) for k, v in latency.items()},
        )
