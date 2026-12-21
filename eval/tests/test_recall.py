"""Métricas e diagnóstico do harness (sem banco nem acervo)."""

from __future__ import annotations

import sys
from pathlib import Path

from insera_core import Chunk, ChunkType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from recall import Fonte, diagnosticar, percentil, resumir  # noqa: E402


def _chunk(ordinal: int, content: str, page: int) -> Chunk:
    return Chunk(ordinal, content, page, page, (), ChunkType.TEXT, 1)


def test_diagnostico_separa_ingestao_de_retrieval() -> None:
    chunks = [_chunk(0, "Valor total: R$ 10,00", 1), _chunk(1, "foro de Curi", 2)]
    chunks.append(_chunk(2, "tiba", 2))
    assert diagnosticar(Fonte("d", 1, "valor total R$ 10,00"), chunks) is None
    assert diagnosticar(Fonte("d", 3, "Valor total"), chunks) == "trecho indexado com outra página"
    assert diagnosticar(Fonte("d", 2, "foro de Curitiba"), chunks) == "trecho partido entre chunks"
    assert diagnosticar(Fonte("d", 1, "multa"), chunks) == "trecho ausente do índice"


def test_recall_exige_todas_as_fontes() -> None:
    perguntas = [{"posicoes": [1]}, {"posicoes": [2, None]}, {"posicoes": [7, 3]}]
    metricas = resumir(perguntas, [5, 12])
    assert metricas["recall@5"] == 1 / 3
    assert metricas["recall@12"] == 2 / 3
    assert metricas["mrr"] == (1 + 1 / 2 + 1 / 3) / 3


def test_percentil() -> None:
    assert percentil([float(i) for i in range(1, 22)], 0.95) == 20.0
