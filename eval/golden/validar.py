"""Valida o golden set.

Sem argumentos, confere só a estrutura. Com ``--pdfs DIR``, confere também o
SHA-256 de cada documento e se cada trecho citado aparece na página indicada,
usando o mesmo parser (e OCR) da ingestão.

    uv run python eval/golden/validar.py
    uv run python eval/golden/validar.py --pdfs /caminho/do/acervo
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

GOLDEN = Path(__file__).with_name("contratos.yaml")
TIPOS = {
    "valor",
    "prazo_vigencia",
    "partes",
    "multa",
    "reajuste",
    "rescisao",
    "comparacao",
    "outro",
}
TOTAL, MIN_SEM_RESPOSTA = 30, 5


def carregar(path: Path = GOLDEN) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def normalizar(texto: str) -> str:
    """Só letras e dígitos, sem acento nem caixa: tolera quebra de linha e espaçamento."""
    decomposto = unicodedata.normalize("NFKD", texto.casefold())
    return re.sub(r"[^a-z0-9]", "", decomposto)


def erros_de_estrutura(golden: dict[str, Any]) -> list[str]:
    erros: list[str] = []
    documentos, perguntas = golden["documentos"], golden["perguntas"]
    if len(perguntas) != TOTAL:
        erros.append(f"esperava {TOTAL} perguntas, há {len(perguntas)}")
    sem = sum(p["sem_resposta"] for p in perguntas)
    if sem < MIN_SEM_RESPOSTA:
        erros.append(f"esperava ao menos {MIN_SEM_RESPOSTA} sem resposta, há {sem}")
    for chave, vezes in Counter(p["id"] for p in perguntas).items():
        if vezes > 1:
            erros.append(f"id repetido: {chave}")
    for p in perguntas:
        pid = p["id"]
        if p["tipo"] not in TIPOS:
            erros.append(f"{pid}: tipo desconhecido {p['tipo']!r}")
        for fonte in p["fontes"]:
            if fonte["documento"] not in documentos:
                erros.append(f"{pid}: documento desconhecido {fonte['documento']!r}")
        if p["sem_resposta"]:
            continue
        if not p["fontes"] or not p["fatos"]:
            erros.append(f"{pid}: pergunta com resposta precisa de fontes e fatos")
        resposta = p["resposta_esperada"].casefold()
        for alternativas in p["fatos"]:
            if not any(a.casefold() in resposta for a in alternativas):
                erros.append(f"{pid}: fato {alternativas} não aparece na resposta esperada")
        if p["tipo"] == "comparacao" and len({f["documento"] for f in p["fontes"]}) < 2:
            erros.append(f"{pid}: comparação precisa de dois documentos")
    return erros


def erros_de_evidencia(golden: dict[str, Any], pasta: Path) -> list[str]:
    from insera_ingestion.ocr import TesseractOcr
    from insera_ingestion.parser import PlumberPdfParser

    # O OpenMP do Tesseract disputa núcleos consigo mesmo e fica muito mais lento.
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    ocr = TesseractOcr()
    if not ocr.available():
        return ["Tesseract com português indisponível"]
    parser = PlumberPdfParser(ocr=ocr)
    erros: list[str] = []
    paginas: dict[str, list[str]] = {}
    for chave, doc in golden["documentos"].items():
        arquivo = pasta / doc["arquivo"]
        if not arquivo.is_file():
            erros.append(f"{chave}: arquivo ausente: {arquivo}")
            continue
        if hashlib.sha256(arquivo.read_bytes()).hexdigest() != doc["sha256"]:
            erros.append(f"{chave}: SHA-256 diferente do registrado")
        if any(f["documento"] == chave for p in golden["perguntas"] for f in p["fontes"]):
            paginas[chave] = [
                normalizar("\n".join([pg.text, *(t.markdown for t in pg.tables)]))
                for pg in parser.parse(arquivo).pages
            ]
    for p in golden["perguntas"]:
        for fonte in p["fontes"]:
            texto = paginas.get(fonte["documento"])
            if texto is None:
                continue
            numero = fonte["pagina"]
            trecho = normalizar(fonte["trecho"])
            if numero <= len(texto) and trecho in texto[numero - 1]:
                continue
            achado = [i for i, t in enumerate(texto, 1) if trecho in t]
            erros.append(
                f"{p['id']}: trecho não está na página {numero} de {fonte['documento']}"
                f" (achado em {achado or 'nenhuma'}): {fonte['trecho']!r}"
            )
    return erros


def main() -> int:
    args = argparse.ArgumentParser(description="Valida o golden set.")
    args.add_argument("--pdfs", type=Path, help="pasta com os PDFs do acervo")
    opcoes = args.parse_args()
    golden = carregar()
    erros = erros_de_estrutura(golden)
    if opcoes.pdfs:
        erros += erros_de_evidencia(golden, opcoes.pdfs)
    for erro in erros:
        print(erro)
    print(f"{len(golden['perguntas'])} perguntas, {len(erros)} erro(s)")
    return 1 if erros else 0


if __name__ == "__main__":
    sys.exit(main())
