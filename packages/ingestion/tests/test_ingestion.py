"""Parser + chunker sobre contratos sintéticos.

Snapshots: ``INSERA_UPDATE_SNAPSHOTS=1 uv run pytest packages/ingestion`` regrava
os arquivos em ``snapshots/``. Revise o diff antes de commitar: mudança de
snapshot é mudança de comportamento do chunking.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
from pathlib import Path

import pytest
from insera_core import Chunk, ChunkType
from insera_ingestion import (
    Line,
    ParsedDocument,
    ParsedPage,
    ParseError,
    PlumberPdfParser,
    StructuralChunker,
    TesseractOcr,
    contextual_text,
    split_sentences,
)
from insera_ingestion.parser import strip_running_headers, table_to_markdown
from insera_testing import contracts

SNAPSHOTS = Path(__file__).parent / "snapshots"
UPDATE = os.environ.get("INSERA_UPDATE_SNAPSHOTS") == "1"


def _parse(path: Path) -> ParsedDocument:
    return PlumberPdfParser(TesseractOcr()).parse(path)


def _snapshot(name: str, chunks: list[Chunk]) -> None:
    data = [{k: v for k, v in dataclasses.asdict(c).items() if k != "content_hash"} for c in chunks]
    path = SNAPSHOTS / f"{name}.json"
    rendered = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if UPDATE or not path.exists():
        SNAPSHOTS.mkdir(exist_ok=True)
        path.write_text(rendered, encoding="utf-8")
        if not UPDATE:
            pytest.fail(f"snapshot {path.name} criado; revise e rode de novo")
    assert json.loads(rendered) == json.loads(path.read_text(encoding="utf-8"))


def _norm(text: str) -> str:
    return re.sub(r"[\s|\-]+", "", text).lower()


def assert_pages_correct(doc: ParsedDocument, chunks: list[Chunk]) -> None:
    """Gate do M1: a página de origem de todo chunk está correta.

    Cada linha de conteúdo do chunk precisa existir no texto de alguma página do
    intervalo [page_start, page_end], e as páginas das pontas precisam conter a
    primeira e a última linha.
    """
    page_text = {p.number: _norm(p.text + "".join(t.markdown for t in p.tables)) for p in doc.pages}
    for chunk in chunks:
        lines = [ln for ln in chunk.content.splitlines() if _norm(ln) and set(ln) - set("|-")]
        span = range(chunk.page_start, chunk.page_end + 1)
        for line in lines:
            probe = _norm(line)[:40]
            assert any(probe in page_text[p] for p in span), (chunk.ordinal, line[:60])
        assert _norm(lines[0])[:40] in page_text[chunk.page_start], chunk.ordinal
        assert _norm(lines[-1])[-40:] in page_text[chunk.page_end], chunk.ordinal


# ---------------------------------------------------------------- contratos


def test_servicos_snapshot_and_pages(tmp_path: Path) -> None:
    doc = _parse(contracts.servicos(tmp_path))
    chunks = StructuralChunker().chunk(doc)
    assert doc.page_count == 4
    assert_pages_correct(doc, chunks)
    _snapshot("servicos", chunks)


def test_servicos_structure(tmp_path: Path) -> None:
    doc = _parse(contracts.servicos(tmp_path))
    chunks = StructuralChunker().chunk(doc)

    # Cabeçalho e rodapé repetidos não entram em nenhum chunk.
    assert doc.metadata["running_lines_removed"] == 8
    assert not any("Página" in c.content or "042/2026 –" in c.content for c in chunks)

    # Título em duas linhas vira um único título.
    assert chunks[0].section_path == ("CONTRATO DE PRESTAÇÃO DE SERVIÇOS DE TECNOLOGIA",)

    # Nenhum chunk mistura cláusulas.
    for c in chunks:
        assert sum(1 for line in c.content.splitlines() if line.startswith("CLÁUSULA")) <= 1

    # Cláusulas viram seções, com o título do contrato como ancestral.
    sections = {c.section_path[-1] for c in chunks}
    assert "CLÁUSULA SEXTA – DA RESCISÃO" in sections
    rescisao = next(c for c in chunks if c.section_path[-1].endswith("DA RESCISÃO"))
    assert "multa rescisória" in rescisao.content
    assert rescisao.section_path[0].startswith("CONTRATO DE PRESTAÇÃO")

    # Tabela inteira, num chunk próprio, na seção certa.
    tables = [c for c in chunks if c.chunk_type is ChunkType.TABLE]
    assert len(tables) == 1
    assert tables[0].content.count("\n| ") == 3  # 3 linhas de dados abaixo do cabeçalho
    assert "R$ 10.000,00" in tables[0].content
    assert tables[0].section_path[-1] == "CLÁUSULA TERCEIRA – DO PREÇO E DO REAJUSTE"
    assert not any("Gestão de incidentes" in c.content for c in chunks if c is not tables[0])

    # Limite de tamanho respeitado e ordinais contíguos.
    assert all(c.token_count <= 500 for c in chunks)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))

    # Cláusula longa atravessa página: chunks com intervalo de páginas.
    assert any(c.page_end > c.page_start for c in chunks)


def test_long_clause_is_split_with_one_sentence_overlap(tmp_path: Path) -> None:
    doc = _parse(contracts.servicos(tmp_path))
    chunks = StructuralChunker().chunk(doc)
    quarta = [c for c in chunks if c.section_path[-1].startswith("CLÁUSULA QUARTA")]
    assert len(quarta) >= 2
    for prev, nxt in zip(quarta, quarta[1:], strict=False):
        last_sentence = split_sentences(prev.content.splitlines()[-1])[-1]
        assert nxt.content.startswith(last_sentence)


def test_aditivo_numbered_headings_without_typography(tmp_path: Path) -> None:
    doc = _parse(contracts.aditivo(tmp_path))
    chunks = StructuralChunker().chunk(doc)
    assert_pages_correct(doc, chunks)
    assert [c.section_path for c in chunks[1:]] == [
        ("1. DO OBJETO",),
        ("2. DO VALOR",),
        ("3. DA RATIFICAÇÃO",),
    ]
    _snapshot("aditivo", chunks)


@pytest.mark.skipif(
    not TesseractOcr().available() and os.environ.get("INSERA_REQUIRE_OCR") != "1",
    reason="tesseract (por) não instalado; o CI define INSERA_REQUIRE_OCR=1",
)
def test_scanned_page_falls_back_to_ocr(tmp_path: Path) -> None:
    doc = _parse(contracts.escaneado(tmp_path))
    assert doc.metadata["ocr_pages"] == [1]
    assert doc.pages[0].ocr
    chunks = StructuralChunker().chunk(doc)
    text = " ".join(c.content for c in chunks)
    # Asserções por conteúdo, não snapshot: a saída do Tesseract varia entre versões.
    assert "47.700,00" in text
    assert any(c.section_path and "VALOR" in c.section_path[-1] for c in chunks)


def test_scanned_page_without_ocr_fails_permanently(tmp_path: Path) -> None:
    class NoOcr:
        def available(self) -> bool:
            return False

        def page_text(self, pdf_path: Path, page_index: int) -> str:
            raise AssertionError("não deveria ser chamado")

    with pytest.raises(ParseError, match="OCR indisponível") as exc:
        PlumberPdfParser(NoOcr()).parse(contracts.escaneado(tmp_path))
    assert exc.value.permanent


def test_corrupted_pdf_fails_permanently(tmp_path: Path) -> None:
    path = tmp_path / "ruim.pdf"
    path.write_bytes(b"%PDF-1.7\nisto nao e um pdf")
    with pytest.raises(ParseError) as exc:
        PlumberPdfParser().parse(path)
    assert exc.value.permanent


def test_encrypted_pdf_fails_permanently(tmp_path: Path) -> None:
    from reportlab.lib import pdfencrypt
    from reportlab.pdfgen.canvas import Canvas

    path = tmp_path / "senha.pdf"
    canvas = Canvas(
        str(path), encrypt=pdfencrypt.StandardEncryption("segredo", canPrint=0), invariant=1
    )
    canvas.drawString(100, 700, "Contrato confidencial")
    canvas.save()
    with pytest.raises(ParseError, match="senha") as exc:
        PlumberPdfParser().parse(path)
    assert exc.value.permanent


# ------------------------------------------------------------------ unidades


def test_split_sentences_keeps_legal_abbreviations() -> None:
    text = (
        "Conforme o art. 5º da Lei nº 13.709/2018, a ACME Ltda. tratará os dados. "
        "O valor é de R$ 1.000,00 por mês; o pagamento vence no dia 10. Fim."
    )
    assert split_sentences(text) == [
        "Conforme o art. 5º da Lei nº 13.709/2018, a ACME Ltda. tratará os dados.",
        "O valor é de R$ 1.000,00 por mês;",
        "o pagamento vence no dia 10.",
        "Fim.",
    ] or split_sentences(text) == [
        "Conforme o art. 5º da Lei nº 13.709/2018, a ACME Ltda. tratará os dados.",
        "O valor é de R$ 1.000,00 por mês; o pagamento vence no dia 10.",
        "Fim.",
    ]


def test_inline_clause_heading_is_split_from_body() -> None:
    line = (
        "CLÁUSULA 3ª - DO PRAZO: O presente contrato vigorará por 12 meses a contar da "
        "assinatura, renovando-se automaticamente por iguais períodos salvo denúncia."
    )
    doc = ParsedDocument(pages=[ParsedPage(1, [Line(line, 1, 0.0, 10.0)])])
    [chunk] = StructuralChunker().chunk(doc)
    assert chunk.section_path == ("CLÁUSULA 3ª - DO PRAZO",)
    assert chunk.content.startswith("CLÁUSULA 3ª - DO PRAZO\nO presente contrato")


def test_hyphenated_line_breaks_are_joined() -> None:
    lines = [
        Line("A CONTRATADA obriga-se a manter a confiden-", 1, 0.0, 10.0),
        Line("cialidade das informações.", 1, 13.0, 10.0),
    ]
    [chunk] = StructuralChunker().chunk(ParsedDocument(pages=[ParsedPage(1, lines)]))
    assert "confidencialidade" in chunk.content
    assert "obriga-se" in chunk.content


def test_running_headers_need_to_repeat_on_every_page_of_short_docs() -> None:
    def page(n: int, body: str) -> ParsedPage:
        return ParsedPage(
            n,
            [
                Line("ACME – Contrato 42", n, 0.0, 8.0),
                Line(body, n, 20.0, 10.0),
                Line(f"Página {n} de 3", n, 800.0, 8.0),
            ],
        )

    pages = [page(1, "Primeira"), page(2, "Segunda"), page(3, "Terceira")]
    pages[2].lines[0] = Line("Texto legítimo no topo", 3, 0.0, 10.0)
    # O rodapé está nas 3 páginas e sai; o cabeçalho falta na página 3 e fica.
    assert strip_running_headers(pages) == 3
    assert [ln.text for ln in pages[0].lines] == ["ACME – Contrato 42", "Primeira"]
    assert [ln.text for ln in pages[2].lines] == ["Texto legítimo no topo", "Terceira"]


def test_table_markdown_drops_empty_rows_and_columns() -> None:
    md, rows = table_to_markdown([["A", None, "B"], [None, None, None], ["1", "", "x|y"]])
    assert rows == 2
    assert md == "| A | B |\n|---|---|\n| 1 | x\\|y |"


def test_contextual_text_prefixes_document_and_section() -> None:
    chunk = Chunk(
        ordinal=0,
        content="Multa de 3 mensalidades.",
        page_start=2,
        page_end=2,
        section_path=("CONTRATO X", "CLÁUSULA SEXTA – DA RESCISÃO"),
        chunk_type=ChunkType.TEXT,
        token_count=7,
    )
    assert contextual_text(chunk, "contrato-x.pdf") == (
        "Documento: contrato-x.pdf\n"
        "Seção: CONTRATO X > CLÁUSULA SEXTA – DA RESCISÃO\n\n"
        "Multa de 3 mensalidades."
    )
