# ruff: noqa: S603, S607  (ferramenta de desenvolvimento: binários fixos do poppler e do tesseract)
"""Cobertura por página: o que o parser indexou contra um texto extraído de forma independente.

A amostragem de chunks só mede o que foi indexado; ela não enxerga conteúdo que
nunca entrou (foi assim que um contrato com o corpo em curvas vetoriais passou
no gate do M1). Aqui o texto de referência vem do poppler (``pdftotext``) e, nas
páginas com pouco texto nativo, de OCR separado (``pdftoppm`` + ``tesseract``).
Para cada página, mede a fração das palavras de referência (4+ caracteres) que
aparecem nos chunks que cobrem a página.

    uv run python eval/cobertura.py /caminho/do/acervo [--minimo 0.7]

Sai com código 1 se alguma página ficar abaixo do mínimo. Páginas de assinatura
eletrônica ou rodapé de sistema podem ficar um pouco abaixo; confira a lista.
Requer poppler-utils e tesseract-ocr (por).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from insera_ingestion import PlumberPdfParser, StructuralChunker, TesseractOcr

PALAVRA = re.compile(r"[a-zà-ú0-9]{4,}")
POUCO_TEXTO = 400  # caracteres alfanuméricos; abaixo disso a referência vem do OCR


def palavras(texto: str) -> set[str]:
    return set(PALAVRA.findall(texto.lower()))


def texto_independente(pdf: Path, pagina: int) -> str:
    n = str(pagina)
    texto = subprocess.run(
        ["pdftotext", "-f", n, "-l", n, "-layout", str(pdf), "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if len(re.sub(r"[^A-Za-z0-9]", "", texto)) >= POUCO_TEXTO:
        return texto
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(
            ["pdftoppm", "-f", n, "-l", n, "-r", "200", "-png", str(pdf), f"{tmp}/pg"],
            check=True,
        )
        imagem = next(Path(tmp).glob("pg*.png"))
        ocr = subprocess.run(
            ["tesseract", str(imagem), "-", "-l", "por", "--psm", "3"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        ).stdout
    return ocr if len(ocr) > len(texto) else texto


def main() -> int:
    args = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    args.add_argument("pasta", type=Path)
    args.add_argument("--minimo", type=float, default=0.7)
    opcoes = args.parse_args()

    abaixo = avaliadas = 0
    for pdf in sorted(opcoes.pasta.glob("*.pdf")):
        doc = PlumberPdfParser(TesseractOcr()).parse(pdf)
        chunks = StructuralChunker().chunk(doc)
        for pagina in range(1, doc.page_count + 1):
            referencia = palavras(texto_independente(pdf, pagina))
            if len(referencia) < 8:
                continue
            indexado: set[str] = set()
            for chunk in chunks:
                if chunk.page_start <= pagina <= chunk.page_end:
                    indexado |= palavras(chunk.content)
            cobertura = len(referencia & indexado) / len(referencia)
            avaliadas += 1
            if cobertura < opcoes.minimo:
                abaixo += 1
                print(f"{pdf.name} p.{pagina}: {cobertura:.0%} de {len(referencia)} palavras")
    print(f"{avaliadas} páginas avaliadas, {abaixo} abaixo de {opcoes.minimo:.0%}")
    return 1 if abaixo else 0


if __name__ == "__main__":
    sys.exit(main())
