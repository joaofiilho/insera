"""Decomposição de perguntas que precisam de mais de uma busca."""

from __future__ import annotations

import logging

from insera_core import Completion, LLMError, LLMProvider

from insera_rag.prompts import PLAN_SYSTEM

log = logging.getLogger(__name__)

MAX_QUERIES = 6
_SCHEMA = {
    "type": "object",
    "properties": {"buscas": {"type": "array", "items": {"type": "string"}}},
    "required": ["buscas"],
    "additionalProperties": False,
}


class QueryPlanner:
    def __init__(self, llm: LLMProvider) -> None:
        self.llm = llm

    async def plan(self, question: str) -> tuple[list[str], Completion | None]:
        """Buscas *além* da pergunta original; vazio para pergunta simples.

        Falha do planejador não derruba a consulta: segue só com a pergunta.
        """
        try:
            data, completion = await self.llm.complete_json(
                system=PLAN_SYSTEM, prompt=question, schema=_SCHEMA, max_tokens=2000
            )
            queries = [q.strip()[:500] for q in data["buscas"] if isinstance(q, str) and q.strip()]
        except (LLMError, KeyError, TypeError) as exc:
            log.warning("planejador indisponível, buscando só a pergunta: %s", exc)
            return [], None
        return queries[:MAX_QUERIES], completion
