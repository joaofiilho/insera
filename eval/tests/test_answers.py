"""Harness de respostas com busca e modelos falsos: regras de nota e resumo."""

from __future__ import annotations

import sys
import uuid
from collections.abc import Sequence
from pathlib import Path

import pytest
from insera_core import TenantContext
from insera_db import SearchHit
from insera_rag import Answerer
from insera_retrieval import Retrieval, RetrievalConfig
from insera_testing import FakeLLM

sys.path.insert(0, str(Path(__file__).parents[1]))
from acervo import codificar, decodificar  # noqa: E402
from answers import avaliar_pergunta, resumir  # noqa: E402

DOC = uuid.uuid4()
PERGUNTA = {
    "id": "X1",
    "tipo": "valor",
    "sem_resposta": False,
    "pergunta": "Qual o valor?",
    "resposta_esperada": "R$ 10,00.",
    "fatos": [["10,00"]],
    "fontes": [{"documento": "a", "pagina": 2, "trecho": "valor de R$ 10,00"}],
}


class Retriever:
    config = RetrievalConfig()

    async def retrieve(
        self, tenant: TenantContext, question: str, *, document_ids: Sequence[object] | None = None
    ) -> Retrieval:
        hit = SearchHit(uuid.uuid4(), DOC, "a.pdf", 0, "O valor de R$ 10,00.", 2, 2, (), 1.0, 1, 1)
        return Retrieval([hit], 0.0, 0.0)


@pytest.mark.parametrize(
    ("resposta", "sustenta", "valida"),
    [
        ("São R$ 10,00 [c:1].", True, True),
        ("São R$ 10,00 [c:1].", False, False),
        ("São R$ 10,00.", True, False),
        ("São R$ 10,00 [c:4].", True, False),
    ],
)
async def test_citation_needs_both_structure_and_support(
    resposta: str, sustenta: bool, valida: bool
) -> None:
    juiz = FakeLLM(
        json_reply={"justificativa": "j", "correta": True, "citacoes_sustentam": sustenta}
    )
    answerer = Answerer(Retriever(), FakeLLM(resposta))  # type: ignore[arg-type]
    item = await avaliar_pergunta(PERGUNTA, TenantContext(uuid.uuid4()), {DOC: "a"}, answerer, juiz)
    assert item["citacao_valida"] is valida
    assert item["contexto_completo"] is True
    assert item["fatos_presentes"] is True


def test_summary_separates_refusals_and_counts_errors_as_wrong() -> None:
    base = {
        "latencia_ms": {"total": 100.0},
        "custo_usd": 0.01,
        "custo_juiz_usd": 0.001,
        "contexto_completo": True,
        "contexto_completo_sem_planejador": False,
        "citou_pagina_esperada": True,
    }
    itens = [
        base | {"sem_resposta": False, "acerto": True, "citacao_valida": True},
        base | {"sem_resposta": True, "acerto": False, "citacao_valida": True},
        {"sem_resposta": False, "acerto": False, "citacao_valida": False, "erro": "x"},
    ]
    resumo = resumir(itens)
    assert resumo["acerto"] == {"ok": 1, "de": 3, "taxa": 0.333}
    assert resumo["acerto_recusas"]["de"] == 1
    assert resumo["citacoes_validas"]["ok"] == 2


def test_vectors_survive_the_frozen_index() -> None:
    assert decodificar(codificar([0.5, -0.25, 0.0])) == [0.5, -0.25, 0.0]
