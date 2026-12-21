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

PARSER_VERSION = "pdfplumber-3"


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
                visible = _visible_chars(parsed)
                needs_ocr = _needs_ocr(page, parsed, visible, self.min_chars)
                if needs_ocr:
                    if ocr_ready:
                        assert self.ocr is not None
                        scanned = _ocr_page(self.ocr, path, index)
                        # Página com texto nativo útil só troca se o OCR enxergar
                        # bem mais: evita piorar páginas legítimas com logotipo.
                        if visible < self.min_chars or _visible_chars(scanned) > 2 * visible:
                            parsed = scanned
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
        page = _clean_page(page, self.min_chars)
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


def _duplicate_chars(
    chars: Sequence[dict[str, Any]], *, same_style: bool, tolerance: float = 1.0
) -> set[int]:
    """Ids dos caracteres repetidos: mesma letra na mesma posição de outro já visto.

    ``same_style`` exige também a mesma fonte e o mesmo tamanho (glifo empilhado);
    sem isso, pega a cópia de outra camada de texto. Usa uma grade para manter o
    custo linear: ``dedupe_chars`` do pdfplumber leva ~0,2 s por página de contrato.
    """
    cell = 2 * tolerance
    grid: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    duplicates: set[int] = set()
    for char in chars:
        text = char["text"]
        if not text.strip():
            continue
        style = (char.get("fontname"), round(float(char.get("size", 0)), 1)) if same_style else ()
        gx, gy = int(char["x0"] // cell), int(char["top"] // cell)
        found = any(
            abs(other["x0"] - char["x0"]) <= tolerance
            and abs(other["top"] - char["top"]) <= tolerance
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            for other in grid.get((text, style, gx + dx, gy + dy), ())
        )
        if found:
            duplicates.add(id(char))
        else:
            grid.setdefault((text, style, gx, gy), []).append(char)
    return duplicates


def _image_coverage(page: Any) -> float:
    area = float(page.width) * float(page.height)
    if not area:
        return 0.0
    covered = 0.0
    for image in page.images:
        width = min(image["x1"], page.width) - max(image["x0"], 0)
        height = min(image["bottom"], page.height) - max(image["top"], 0)
        if width > 0 and height > 0:
            covered += width * height
    return covered / area


def _clean_page(page: Any, min_chars: int) -> Any:
    """Remove ruído de geração do PDF antes de extrair texto.

    - Glifos empilhados (negrito falso): cada glifo é desenhado duas vezes na
      mesma posição e o texto sai como "ccoolleettaa".
    - Camada de texto duplicada: PDFs com uma segunda camada (por exemplo um OCR
      sobreposto) repetem o texto com fonte, tamanho e posição ligeiramente
      diferentes. Só é removida quando a duplicata é uma fração grande da página
      (30% ou mais); abaixo disso, letras repetidas de verdade ("ss", "rr")
      poderiam ser confundidas com duplicatas.
    - Carimbos laterais girados (assinatura digital, número de folha) saem como
      linhas invertidas misturadas ao corpo. São descartados quando a maioria
      dos caracteres da página é horizontal. Em uma página que é praticamente só
      imagem, o carimbo é o único texto nativo: descartá-lo deixa a página sem
      texto, e o fluxo normal a envia para OCR. Uma página inteira girada, sem
      imagem de fundo, mantém o texto.
    """
    chars = page.chars
    drop = _duplicate_chars(chars, same_style=True)
    layered = _duplicate_chars(chars, same_style=False, tolerance=1.5)
    if chars and len(layered) >= 0.3 * len(chars):
        drop = layered
    kept = [c for c in chars if c["text"].strip() and id(c) not in drop]
    upright = sum(1 for c in kept if c.get("upright", True))
    rotated = len(kept) - upright
    scan_with_stamp = upright < min_chars and _image_coverage(page) >= 0.5
    drop_rotated = bool(rotated) and (upright >= rotated or scan_with_stamp)
    if not drop and not drop_rotated:
        return page
    return page.filter(
        lambda o: (
            o.get("object_type") != "char"
            or (id(o) not in drop and (not drop_rotated or o.get("upright", True)))
        )
    )


# Abaixo disto, uma página com muitas curvas vetoriais ou cobertura de imagem é
# suspeita de ter o corpo desenhado (texto convertido em curvas, ou imagem com
# carimbo nativo por cima) e não como texto extraível.
SPARSE_TEXT_CHARS = 300
VECTOR_HEAVY_CURVES = 300
IMAGE_HEAVY_COVERAGE = 0.5


def _visible_chars(parsed: ParsedPage) -> int:
    lines = sum(len(line.text.replace(" ", "")) for line in parsed.lines)
    return lines + sum(len(t.markdown.replace(" ", "")) for t in parsed.tables)


def _needs_ocr(page: Any, parsed: ParsedPage, visible: int, min_chars: int) -> bool:
    """Decide se o texto nativo da página não representa o conteúdo dela.

    Dois casos: (1) praticamente sem texto e com imagem (escaneado); (2) pouco
    texto nativo, mas a página é dominada por curvas vetoriais ou por imagem.
    O caso 2 pegou um contrato em que o corpo era texto convertido em curvas:
    só o carimbo de assinatura (~200 caracteres) era texto nativo, e o limite
    absoluto de ``min_chars`` nunca disparava o OCR.
    """
    if visible < min_chars and not parsed.tables and page.images:
        return True
    if visible >= SPARSE_TEXT_CHARS:
        return False
    return len(page.curves) >= VECTOR_HEAVY_CURVES or (
        bool(page.images) and _image_coverage(page) >= IMAGE_HEAVY_COVERAGE
    )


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
