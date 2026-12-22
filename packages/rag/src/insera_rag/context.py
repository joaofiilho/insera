"""Seleção e formatação dos trechos que vão para o modelo."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from xml.sax.saxutils import escape, quoteattr

from insera_db import SearchHit


@dataclass(frozen=True, slots=True)
class Excerpt:
    number: int
    """Apelido curto usado na citação. Copiar 36 caracteres de UUID erra mais e
    custa mais tokens; o número volta a ser chunk_id no servidor."""
    hit: SearchHit


def interleave(results: Sequence[Sequence[SearchHit]], limit: int) -> list[SearchHit]:
    """Alterna entre as buscas, para que nenhuma monopolize o contexto."""
    seen: set[object] = set()
    out: list[SearchHit] = []
    for position in range(max((len(r) for r in results), default=0)):
        for hits in results:
            if position < len(hits) and hits[position].chunk_id not in seen and len(out) < limit:
                seen.add(hits[position].chunk_id)
                out.append(hits[position])
    return out


def build_context(hits: Sequence[SearchHit], max_chars: int) -> list[Excerpt]:
    """Aplica o orçamento na ordem de relevância e reordena por documento e
    posição, para que cláusulas vizinhas fiquem juntas sem fundir chunks (a
    citação precisa continuar apontando para um só)."""
    chosen: list[SearchHit] = []
    used = 0
    for hit in hits:
        if chosen and used + len(hit.content) > max_chars:
            continue
        chosen.append(hit)
        used += len(hit.content)
    first: dict[object, int] = {}
    for i, hit in enumerate(chosen):
        first.setdefault(hit.document_id, i)
    chosen.sort(key=lambda h: (first[h.document_id], h.ordinal))
    return [Excerpt(i, h) for i, h in enumerate(chosen, 1)]


def render_prompt(question: str, excerpts: Sequence[Excerpt]) -> str:
    blocks = []
    for e in excerpts:
        h = e.hit
        pages = str(h.page_start) if h.page_start == h.page_end else f"{h.page_start}-{h.page_end}"
        attrs = (
            f"n={quoteattr(str(e.number))} documento={quoteattr(h.filename)}"
            f" paginas={quoteattr(pages)}"
        )
        if h.section_path:
            attrs += f" secao={quoteattr(' > '.join(h.section_path))}"
        # A abertura do documento identifica partes e objeto; sem ela o modelo só
        # tem o nome do arquivo para saber de qual contrato é o trecho.
        head = (
            f"<inicio_do_documento>{escape(h.context[:300])}</inicio_do_documento>\n"
            if h.context
            else ""
        )
        blocks.append(f"<trecho {attrs}>\n{head}{escape(h.content)}\n</trecho>")
    return "\n\n".join(blocks) + f"\n\nPergunta: {question}"
