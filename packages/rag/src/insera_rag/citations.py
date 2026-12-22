"""Validação estrutural das citações e detecção de recusa."""

from __future__ import annotations

import re
from dataclasses import dataclass

from insera_rag.prompts import NO_ANSWER

# [c:3], e também as variações [c:3, c:5] e [c:3,5] que modelos às vezes produzem.
_MARKER = re.compile(r"\[\s*c\s*:\s*([^\]]*)\]", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class CitationCheck:
    cited: tuple[int, ...]
    """Números válidos, na ordem em que aparecem, sem repetição."""
    invalid: tuple[str, ...]
    """Marcadores que não correspondem a nenhum trecho do contexto."""


def check_citations(text: str, available: int) -> CitationCheck:
    cited: dict[int, None] = {}
    invalid: list[str] = []
    for marker in _MARKER.finditer(text):
        for part in marker.group(1).split(","):
            value = re.sub(r"^\s*c\s*:", "", part, flags=re.IGNORECASE).strip()
            if value.isdecimal() and 1 <= int(value) <= available:
                cited.setdefault(int(value))
            else:
                invalid.append(value)
    return CitationCheck(tuple(cited), tuple(invalid))


def is_refusal(text: str) -> bool:
    """O prompt manda começar a recusa com uma frase fixa."""
    return text.lstrip(" \n*_>#").startswith(NO_ANSWER.rstrip("."))
