"""Parser de PDF nativo com layout, tabelas e OCR de fallback por página.

Usa pdfplumber (MIT) em vez de PyMuPDF, que é AGPL ou licença comercial da
Artifex: num SaaS fechado, AGPL exigiria abrir o código ou pagar licença. O custo
é desempenho (pdfminer é Python puro), aceitável para a meta de < 60 s por
contrato de 30 páginas. A interface ``PdfParser`` permite trocar o motor.
"""

from __future__ import annotations

import logging
import re
import statistics
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from insera_ingestion.model import Line, ParsedDocument, ParsedPage, ParseError, Table
from insera_ingestion.ocr import OcrEngine

log = logging.getLogger(__name__)

PARSER_VERSION = "pdfplumber-1"


class PdfParser(Protocol):
    def parse(self, path: Path) -> ParsedDocument: ...


_BOLD = re.compile(r"bold|black|heavy|semibold|demi", re.IGNORECASE)
_DIGITS = re.compile(r"\d+")


class PlumberPdfParser:
    def __init__(
        self,
        ocr: OcrEngine | None = None,
        *,
        min_chars_for_text_page: int = 25,
        max_pages: int = 2000,
    ) -> None:
        self.ocr = ocr
        self.min_chars = min_chars_for_text_page
        self.max_pages = max_pages

    def parse(self, path: Path) -> ParsedDocument:
        try:
            pdf = pdfplumber.open(path)
        except PdfminerException as exc:
            cause = exc.args[0] if exc.args else exc
            if isinstance(cause, PDFPasswordIncorrect | PDFEncryptionError):
                raise ParseError("PDF protegido por senha", permanent=True) from exc
            raise ParseError(f"PDF inválido ou corrompido: {cause!r}", permanent=True) from exc

        ocr_ready = self.ocr is not None and self.ocr.available()
        pages: list[ParsedPage] = []
        ocr_pages: list[int] = []
        ocr_skipped: list[int] = []
        with pdf:
            if len(pdf.pages) > self.max_pages:
                raise ParseError(f"PDF com mais de {self.max_pages} páginas", permanent=True)
            for index, page in enumerate(pdf.pages):
                parsed = self._parse_page(page, index + 1)
                visible = sum(len(line.text.replace(" ", "")) for line in parsed.lines)
                if visible < self.min_chars and not parsed.tables and page.images:
                    if ocr_ready:
                        assert self.ocr is not None
                        parsed = _ocr_page(self.ocr, path, index)
                        ocr_pages.append(index + 1)
                    else:
                        ocr_skipped.append(index + 1)
                pages.append(parsed)

        removed = strip_running_headers(pages)
        document = ParsedDocument(
            pages=pages,
            metadata={
                "parser": PARSER_VERSION,
                "ocr_pages": ocr_pages,
                "ocr_unavailable_pages": ocr_skipped,
                "running_lines_removed": removed,
            },
        )
        if document.char_count == 0:
            reason = (
                "documento escaneado e OCR indisponível"
                if ocr_skipped
                else "nenhum texto extraível no documento"
            )
            raise ParseError(reason, permanent=True)
        return document

    def _parse_page(self, page: Any, number: int) -> ParsedPage:
        tables: list[Table] = []
        text_area = page
        for found in page.find_tables():
            markdown, rows = table_to_markdown(found.extract())
            if rows:
                tables.append(Table(markdown=markdown, page=number, top=found.bbox[1], rows=rows))
            # Texto dentro da tabela sai só no markdown, nunca duplicado como linha solta.
            text_area = text_area.outside_bbox(found.bbox, strict=False)

        lines: list[Line] = []
        for raw in text_area.extract_text_lines(strip=True, return_chars=True):
            text = _clean(raw["text"])
            if not text:
                continue
            chars = [c for c in raw["chars"] if c.get("text", "").strip()]
            sizes = [float(c["size"]) for c in chars] or [0.0]
            bold = sum(1 for c in chars if _BOLD.search(c.get("fontname", ""))) > len(chars) / 2
            lines.append(
                Line(
                    text=text,
                    page=number,
                    top=float(raw["top"]),
                    font_size=round(statistics.median(sizes), 1),
                    bold=bold,
                )
            )
        return ParsedPage(number=number, lines=lines, tables=tables)


def _ocr_page(ocr: OcrEngine, path: Path, index: int) -> ParsedPage:
    number = index + 1
    text = ocr.page_text(path, index)
    lines = [
        Line(text=cleaned, page=number, top=float(i))
        for i, raw in enumerate(text.splitlines())
        if (cleaned := _clean(raw))
    ]
    return ParsedPage(number=number, lines=lines, ocr=True)


def _clean(text: str) -> str:
    text = text.replace("\u00ad", "").replace("\ufb01", "fi").replace("\ufb02", "fl")
    return re.sub(r"\s+", " ", text).strip()


def table_to_markdown(rows: Sequence[Sequence[str | None]]) -> tuple[str, int]:
    """Converte linhas extraídas em tabela markdown. Remove linhas e colunas vazias."""
    cells = [[_clean(c or "").replace("|", "\\|") for c in row] for row in rows]
    cells = [row for row in cells if any(row)]
    if not cells:
        return "", 0
    width = max(len(r) for r in cells)
    cells = [r + [""] * (width - len(r)) for r in cells]
    keep = [i for i in range(width) if any(r[i] for r in cells)]
    cells = [[r[i] for i in keep] for r in cells]
    header, body = cells[0], cells[1:]
    out = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    out += ["| " + " | ".join(r) + " |" for r in body]
    return "\n".join(out), len(cells)


def _signature(text: str) -> str:
    return _DIGITS.sub("#", text.lower())


def strip_running_headers(pages: Iterable[ParsedPage], edge_lines: int = 2) -> int:
    """Remove cabeçalhos e rodapés repetidos (ex.: "Página 3 de 10", nome da empresa).

    Uma linha nas bordas da página, normalizada sem dígitos, que se repete em pelo
    menos metade das páginas (em todas, se o documento tiver menos de 6), é ruído
    de layout e polui chunks e busca.
    """
    pages = list(pages)
    if len(pages) < 2:
        return 0
    counts: Counter[str] = Counter()
    for page in pages:
        edges = page.lines[:edge_lines] + page.lines[-edge_lines:]
        counts.update({_signature(line.text) for line in edges})
    # Documentos curtos: a linha precisa aparecer em todas as páginas.
    threshold = len(pages) if len(pages) < 6 else max(3, len(pages) // 2)
    running = {sig for sig, n in counts.items() if n >= threshold}
    if not running:
        return 0
    removed = 0
    for page in pages:
        n = len(page.lines)
        edge_idx = set(range(min(edge_lines, n))) | set(range(max(0, n - edge_lines), n))
        kept = [
            line
            for i, line in enumerate(page.lines)
            if not (i in edge_idx and _signature(line.text) in running)
        ]
        removed += n - len(kept)
        page.lines = kept
    return removed
