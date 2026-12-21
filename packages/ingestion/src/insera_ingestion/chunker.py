"""Chunking estrutural de contratos B2B.

Regras:
- títulos de seção vêm da numeração jurídica (CLÁUSULA PRIMEIRA, 1. DO OBJETO,
  ANEXO I) e, na falta dela, da tipografia (fonte maior ou negrito em caixa alta);
- um chunk nunca atravessa cláusulas: a cláusula é a unidade que o usuário cita;
- dentro de uma cláusula, parágrafos são agrupados até ``max_tokens``, com
  sobreposição de uma sentença entre chunks consecutivos;
- tabela nunca é quebrada e vira um chunk ``table`` próprio;
- parágrafos não atravessam páginas, para que ``page_start``/``page_end`` de cada
  chunk sejam exatos (requisito de citação por página).
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace

from insera_core import Chunk, ChunkType

from insera_ingestion.model import Line, ParsedDocument, Table

TokenCounter = Callable[[str], int]


def approx_tokens(text: str) -> int:
    """Estimativa conservadora para português (~3,6 caracteres por token).

    Superestima levemente, o que gera chunks um pouco menores, nunca maiores que o
    limite. O M2 pode trocar pelo tokenizer do modelo de embedding.
    """
    return max(1, math.ceil(len(text) / 3.6))


_UP = "A-ZÁÉÍÓÚÂÊÔÃÕÇÀÜ"
# CLÁUSULA PRIMEIRA, CLÁUSULA 1ª, Cláusula Décima Segunda
_CLAUSE = re.compile(
    rf"^CL[ÁA]USULA\s+(?:\d{{1,3}}\s*[ªº°a]?|[{_UP}]+(?:\s+[{_UP}]+)?)(?=$|[\s.:\-–—])",
    re.IGNORECASE,
)
_TOP = re.compile(r"^(?:ANEXO|AP[ÊE]NDICE|CAP[ÍI]TULO|T[ÍI]TULO)\b(?:\s+[IVXLC\d]+)?")
# 1. DO OBJETO / 2) DAS OBRIGAÇÕES (título curto em caixa alta)
_NUMBERED_TITLE = re.compile(rf"^\d{{1,2}}\s*[.)\-–]\s*[{_UP}][{_UP}\s,/\-–]{{2,90}}$")
# Fronteiras de parágrafo que não são títulos: 5.1, §2º, Parágrafo único, a), I -
_BOUNDARY = re.compile(
    r"^(?:\d{1,2}(?:\.\d{1,2})+\.?\s|§\s*\d+|par[áa]grafo\s+(?:[úu]nico|\d+|primeiro|segundo"
    r"|terceiro|quarto|quinto)|[a-z]\)\s|[IVX]{1,5}\s*[-–)]\s)",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.!?;:]\"?$")
_SPLIT = re.compile(rf"(?<=[.!?;])\s+(?=[\"“(]?[{_UP}0-9])")
_ABBREV = re.compile(
    r"(?:\b(?:art|arts|inc|al|n|nº|no|sr|sra|dr|dra|ltda|cia|fls|cf|p|pg|pág|ex|obs|av|"
    r"tel|min|máx|aprox|etc|vol|cap|s\.a|me|epp)|\b[A-Z])\.$",
    re.IGNORECASE,
)


def split_sentences(text: str) -> list[str]:
    parts = _SPLIT.split(text)
    out: list[str] = []
    for part in parts:
        if out and _ABBREV.search(out[-1]):
            out[-1] = f"{out[-1]} {part}"
        else:
            out.append(part)
    return [p.strip() for p in out if p.strip()]


@dataclass(frozen=True, slots=True)
class ChunkerConfig:
    max_tokens: int = 500
    overlap_sentences: int = 1
    heading_size_ratio: float = 1.15
    top_level_size_ratio: float = 1.4
    max_heading_chars: int = 140


@dataclass(slots=True)
class _Heading:
    text: str
    level: int
    page: int


@dataclass(slots=True)
class _Paragraph:
    text: str
    page: int
    starts_block: bool = False


@dataclass(slots=True)
class _TableUnit:
    table: Table


_Unit = _Heading | _Paragraph | _TableUnit


@dataclass(slots=True)
class _Piece:
    text: str
    page: int
    is_heading: bool = False
    is_overlap: bool = False


@dataclass(slots=True)
class _Buffer:
    path: tuple[str, ...]
    pieces: list[_Piece] = field(default_factory=list)
    tokens: int = 0

    @property
    def has_body(self) -> bool:
        return any(not (p.is_heading or p.is_overlap) for p in self.pieces)


class StructuralChunker:
    def __init__(
        self,
        config: ChunkerConfig | None = None,
        count_tokens: TokenCounter = approx_tokens,
    ) -> None:
        self.config = config or ChunkerConfig()
        self.count = count_tokens

    # ------------------------------------------------------------------ units
    def _body_size(self, doc: ParsedDocument) -> float | None:
        sizes: list[float] = []
        for page in doc.pages:
            for line in page.lines:
                if line.font_size:
                    sizes.extend([line.font_size] * len(line.text))
        return statistics.median(sizes) if sizes else None

    def _heading(self, line: Line, body: float | None) -> tuple[int, str, str] | None:
        """Retorna (nível, título, resto do texto) se a linha abre uma seção."""
        text = line.text
        cfg = self.config
        if _TOP.match(text) and len(text) <= cfg.max_heading_chars:
            return 1, text, ""
        if m := _CLAUSE.match(text):
            if len(text) <= cfg.max_heading_chars:
                return 2, text, ""
            # "CLÁUSULA 3ª - DO PRAZO: O presente contrato..." → título + corpo
            cut = re.search(r"[:.](?:\s|$)", text[m.end() :])
            if cut and m.end() + cut.start() <= cfg.max_heading_chars:
                end = m.end() + cut.start()
                return 2, text[:end].strip(), text[end + 1 :].strip()
            return 2, text[: m.end()].strip(), text[m.end() :].strip(" -–—:.")
        if _NUMBERED_TITLE.match(text):
            return 2, text, ""
        if body and line.font_size and len(text) <= cfg.max_heading_chars:
            ratio = line.font_size / body
            if ratio >= cfg.top_level_size_ratio:
                return 1, text, ""
            if ratio >= cfg.heading_size_ratio:
                return 2, text, ""
        letters = [c for c in text if c.isalpha()]
        if (
            line.bold
            and letters
            and len(text) <= 100
            and sum(c.isupper() for c in letters) / len(letters) >= 0.8
            and not _SENTENCE_END.search(text.rstrip(":"))
        ):
            return 2, text, ""
        return None

    def _units(self, doc: ParsedDocument) -> Iterator[_Unit]:
        body = self._body_size(doc)
        for page in doc.pages:
            items: list[tuple[float, Line | Table]] = [(ln.top, ln) for ln in page.lines]
            items += [(t.top, t) for t in page.tables]
            items.sort(key=lambda it: it[0])
            para: list[str] = []
            starts_block = False

            def flush(number: int = page.number) -> Iterator[_Paragraph]:
                nonlocal para, starts_block
                if para:
                    yield _Paragraph(_join(para), number, starts_block)
                para, starts_block = [], False

            pending: _Heading | None = None

            def emit_pending() -> Iterator[_Heading]:
                nonlocal pending
                if pending is not None:
                    yield pending
                pending = None

            prev: Line | None = None
            for _, item in items:
                if isinstance(item, Table):
                    yield from emit_pending()
                    yield from flush()
                    yield _TableUnit(item)
                    prev = None
                    continue
                heading = self._heading(item, body)
                if heading:
                    yield from flush()
                    level, title, rest = heading
                    if (
                        pending is not None
                        and prev is not None
                        and pending.level == level
                        and prev.font_size == item.font_size
                        and prev.bold == item.bold
                        and item.top - prev.top <= (item.font_size or 10) * 1.6
                        and not (_CLAUSE.match(title) or _TOP.match(title))
                    ):
                        # Título quebrado em mais de uma linha.
                        pending.text = f"{pending.text} {title}"
                    else:
                        yield from emit_pending()
                        pending = _Heading(title, level, page.number)
                    if rest:
                        yield from emit_pending()
                        para = [rest]
                    prev = item
                    continue
                yield from emit_pending()
                gap_break = (
                    prev is not None
                    and prev.font_size
                    and item.top - prev.top > prev.font_size * 2.0
                )
                if _BOUNDARY.match(item.text) or gap_break:
                    yield from flush()
                    starts_block = True
                para.append(item.text)
                prev = item
            yield from emit_pending()
            yield from flush()

    # ----------------------------------------------------------------- chunks
    def chunk(self, doc: ParsedDocument) -> list[Chunk]:
        chunks: list[Chunk] = []
        stack: list[_Heading] = []
        buf = _Buffer(path=())

        def emit(pieces: Sequence[_Piece], path: tuple[str, ...], kind: ChunkType) -> None:
            content = "\n".join(p.text for p in pieces).strip()
            if not content:
                return
            chunks.append(
                Chunk(
                    ordinal=len(chunks),
                    content=content,
                    page_start=min(p.page for p in pieces),
                    page_end=max(p.page for p in pieces),
                    section_path=path,
                    chunk_type=kind,
                    token_count=self.count(content),
                )
            )

        def flush(carry_overlap: bool) -> None:
            nonlocal buf
            if not buf.has_body:
                return  # títulos sem corpo seguem para o próximo chunk
            emit(buf.pieces, buf.path, ChunkType.TEXT)
            carry: list[_Piece] = []
            if carry_overlap and self.config.overlap_sentences:
                last = buf.pieces[-1]
                tail = split_sentences(last.text)[-self.config.overlap_sentences :]
                if tail:
                    carry = [_Piece(" ".join(tail), last.page, is_overlap=True)]
            buf = _Buffer(
                path=buf.path, pieces=carry, tokens=sum(self.count(p.text) for p in carry)
            )

        def add(piece: _Piece) -> None:
            tokens = self.count(piece.text)
            if buf.has_body and buf.tokens + tokens > self.config.max_tokens:
                flush(carry_overlap=True)
            buf.pieces.append(piece)
            buf.tokens += tokens

        for unit in self._units(doc):
            if isinstance(unit, _Heading):
                flush(carry_overlap=False)
                if not buf.has_body and buf.pieces and buf.pieces[0].is_heading:
                    headings = [p for p in buf.pieces if p.is_heading]
                else:
                    headings = []
                stack = [h for h in stack if h.level < unit.level] + [unit]
                path = tuple(h.text for h in stack)
                # Título que estava pendente (seção sem corpo) só é mantido se for
                # ancestral do novo; irmãos vazios são descartados.
                keep = [p for p in headings if p.text in path]
                buf = _Buffer(path=path, pieces=keep, tokens=sum(self.count(p.text) for p in keep))
                buf.pieces.append(_Piece(unit.text, unit.page, is_heading=True))
                buf.tokens += self.count(unit.text)
            elif isinstance(unit, _TableUnit):
                flush(carry_overlap=False)
                lead = [p for p in buf.pieces if p.is_heading]
                emit(
                    [*lead, _Piece(unit.table.markdown, unit.table.page)], buf.path, ChunkType.TABLE
                )
                buf = _Buffer(path=buf.path)
            else:
                if self.count(unit.text) <= self.config.max_tokens:
                    add(_Piece(unit.text, unit.page))
                else:
                    for sentence in _pack(
                        split_sentences(unit.text), self.config.max_tokens, self.count
                    ):
                        add(_Piece(sentence, unit.page))
        flush(carry_overlap=False)
        context = document_context(chunks)
        return [replace(c, context=context) for c in chunks]


def _pack(sentences: Sequence[str], limit: int, count: TokenCounter) -> Iterator[str]:
    """Agrupa sentenças em blocos <= limit; sentença maior que o limite é cortada por palavras."""
    current: list[str] = []
    size = 0
    for sentence in sentences:
        n = count(sentence)
        if n > limit:
            if current:
                yield " ".join(current)
                current, size = [], 0
            words = sentence.split()
            piece: list[str] = []
            for word in words:
                if piece and count(" ".join([*piece, word])) > limit:
                    yield " ".join(piece)
                    piece = []
                piece.append(word)
            if piece:
                yield " ".join(piece)
            continue
        if current and size + n > limit:
            yield " ".join(current)
            current, size = [], 0
        current.append(sentence)
        size += n
    if current:
        yield " ".join(current)


def _join(lines: Sequence[str]) -> str:
    """Junta linhas de um parágrafo, desfazendo hifenização de fim de linha."""
    out = ""
    for line in lines:
        if out.endswith("-") and line[:1].islower():
            out = out[:-1] + line
        elif out:
            out = f"{out} {line}"
        else:
            out = line
    return out


CONTEXT_CHARS = 500


def document_context(chunks: Sequence[Chunk]) -> str:
    """Abertura do documento, onde contratos trazem número, partes e objeto.

    Determinístico e sem custo; um resumo gerado por LLM é a evolução possível.
    """
    text = " ".join(" ".join(c.content.split()) for c in chunks[:5])
    if len(text) <= CONTEXT_CHARS:
        return text
    return text[:CONTEXT_CHARS].rsplit(" ", 1)[0]


def contextual_text(chunk: Chunk, document_name: str) -> str:
    """Texto enviado ao modelo de embedding: cabeçalho contextual + conteúdo.

    Melhora o recall de perguntas que citam o documento ou a cláusula
    ("qual a multa do contrato X?") sem poluir o texto exibido na citação.
    """
    header = [f"Documento: {document_name}"]
    if chunk.context:
        header.append("Início do documento: " + chunk.context)
    if chunk.section_path:
        header.append("Seção: " + " > ".join(chunk.section_path))
    return "\n".join(header) + "\n\n" + chunk.content
