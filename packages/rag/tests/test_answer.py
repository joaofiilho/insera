"""Orquestração com busca e modelo falsos."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

import pytest
from insera_core import TenantContext
from insera_db import SearchHit
from insera_rag import NO_ANSWER, Answer, Answerer, AnswerStatus, Delta, QueryPlanner, Sources
from insera_retrieval import Retrieval, RetrievalConfig
from insera_testing import FakeLLM


def hit(name: str) -> SearchHit:
    return SearchHit(uuid4(), uuid4(), name, 0, f"conteúdo de {name}", 1, 1, (), 1.0, 1, None)


class FakeRetriever:
    config = RetrievalConfig(top_k=2)

    def __init__(self, results: dict[str, list[SearchHit]]) -> None:
        self.results = results
        self.queries: list[str] = []

    async def retrieve(
        self, tenant: TenantContext, question: str, *, document_ids: Sequence[UUID] | None = None
    ) -> Retrieval:
        self.queries.append(question)
        return Retrieval(self.results.get(question, []), 0.0, 0.0)


async def run(answerer: Answerer, question: str = "p") -> list[Sources | Delta | Answer]:
    return [e async for e in answerer.answer(TenantContext(uuid4()), question)]


async def test_streams_sources_text_and_validated_answer() -> None:
    retriever = FakeRetriever({"p": [hit("a"), hit("b")]})
    events = await run(Answerer(retriever, FakeLLM("Vale 10 [c:2].")))  # type: ignore[arg-type]
    assert isinstance(events[0], Sources)
    answer = events[-1]
    assert isinstance(answer, Answer)
    assert "".join(e.text for e in events if isinstance(e, Delta)) == answer.text
    assert answer.status is AnswerStatus.ANSWERED
    assert [e.number for e in answer.cited] == [2]


@pytest.mark.parametrize(
    ("reply", "stop", "status"),
    [
        ("Vale 10 [c:7].", "end_turn", AnswerStatus.INVALID_CITATIONS),
        ("Vale 10.", "end_turn", AnswerStatus.INVALID_CITATIONS),
        (NO_ANSWER, "end_turn", AnswerStatus.NO_ANSWER),
        ("Vale", "max_tokens", AnswerStatus.TRUNCATED),
        ("", "refusal", AnswerStatus.BLOCKED),
    ],
)
async def test_final_status(reply: str, stop: str, status: AnswerStatus) -> None:
    retriever = FakeRetriever({"p": [hit("a")]})
    llm = FakeLLM(reply, stop_reason=stop)
    answer = (await run(Answerer(retriever, llm)))[-1]  # type: ignore[arg-type]
    assert isinstance(answer, Answer)
    assert answer.status is status


async def test_nothing_retrieved_does_not_call_the_model() -> None:
    llm = FakeLLM()
    answer = (await run(Answerer(FakeRetriever({}), llm)))[-1]  # type: ignore[arg-type]
    assert isinstance(answer, Answer)
    assert (answer.status, answer.text, llm.prompts) == (AnswerStatus.NO_ANSWER, NO_ANSWER, [])


async def test_planned_queries_widen_the_context() -> None:
    a, b, c, d = hit("a"), hit("b"), hit("c"), hit("d")
    retriever = FakeRetriever({"p": [a, b], "x": [c], "y": [d]})
    planner = QueryPlanner(FakeLLM(json_reply={"buscas": ["x", " ", "y"]}))
    answer = (await run(Answerer(retriever, FakeLLM(), planner)))[-1]  # type: ignore[arg-type]
    assert isinstance(answer, Answer)
    assert answer.queries == ["p", "x", "y"]
    assert {e.hit for e in answer.excerpts} == {a, b, c, d}
    assert answer.usage.input_tokens == 200


async def test_planner_failure_falls_back_to_the_question() -> None:
    retriever = FakeRetriever({"p": [hit("a")]})
    planner = QueryPlanner(FakeLLM(fail=True))
    answer = (await run(Answerer(retriever, FakeLLM(), planner)))[-1]  # type: ignore[arg-type]
    assert isinstance(answer, Answer)
    assert (answer.queries, answer.status) == (["p"], AnswerStatus.ANSWERED)
