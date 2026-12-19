"""Representação intermediária entre parser e chunker.

O chunker depende só destes tipos, então trocar o parser (Docling, OCR
gerenciado) não mexe nas regras de chunking.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    page: int
    top: float
    font_size: float | None = None
    """None quando a linha veio de OCR (sem informação tipográfica)."""
    bold: bool = False


@dataclass(frozen=True, slots=True)
class Table:
    markdown: str
    page: int
    top: float
    rows: int


@dataclass(slots=True)
class ParsedPage:
    number: int
    lines: list[Line] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    ocr: bool = False

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)


@dataclass(slots=True)
class ParsedDocument:
    pages: list[ParsedPage]
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def char_count(self) -> int:
        return sum(len(p.text) for p in self.pages) + sum(
            len(t.markdown) for p in self.pages for t in p.tables
        )


class ParseError(Exception):
    """Falha de parsing.

    ``permanent`` indica que tentar de novo não adianta (arquivo corrompido,
    protegido por senha, sem texto). O worker falha o job sem novas tentativas.
    """

    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent
