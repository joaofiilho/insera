"""Gera contratos sintéticos em PDF para testes de parser e chunker.

Os PDFs são gerados de forma determinística (``invariant=1``) a cada execução, em
vez de versionados como binários: o texto-fonte fica legível no repositório e as
asserções de página podem ser derivadas dele.

Layouts cobertos:
- ``servicos``: título grande, cláusulas por extenso em negrito, subcláusulas,
  parágrafo único, tabela com grade, cabeçalho/rodapé repetidos, cláusula que
  atravessa a quebra de página;
- ``aditivo``: títulos numerados ("1. DO OBJETO") sem diferença tipográfica;
- ``escaneado``: página só com imagem (exige OCR).
"""

from __future__ import annotations

import io
from pathlib import Path

import pypdfium2 as pdfium
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, TableStyle
from reportlab.platypus import Table as RLTable

BODY = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=13, spaceAfter=6)
CLAUSE = ParagraphStyle(
    "clause", fontName="Helvetica-Bold", fontSize=10.5, leading=14, spaceBefore=8, spaceAfter=4
)
TITLE = ParagraphStyle(
    "title", fontName="Helvetica-Bold", fontSize=16, leading=20, alignment=1, spaceAfter=14
)
PLAIN_HEADING = ParagraphStyle(
    "plain", fontName="Helvetica", fontSize=10, leading=13, spaceBefore=8, spaceAfter=4
)

FILLER = (
    "A CONTRATADA deverá manter equipe técnica qualificada durante toda a vigência deste "
    "instrumento, observadas as normas de segurança da informação da CONTRATANTE. "
    "Eventuais substituições de profissionais serão comunicadas por escrito com "
    "antecedência mínima de 5 (cinco) dias úteis. "
)

SERVICOS: list[tuple[str, str]] = [
    ("title", "CONTRATO DE PRESTAÇÃO DE SERVIÇOS DE TECNOLOGIA"),
    (
        "body",
        "Pelo presente instrumento particular, de um lado ACME INDÚSTRIA S.A., inscrita no "
        "CNPJ sob o nº 12.345.678/0001-90, doravante denominada CONTRATANTE, e de outro lado "
        "BETA SISTEMAS LTDA., inscrita no CNPJ sob o nº 98.765.432/0001-10, doravante "
        "denominada CONTRATADA, têm entre si justo e contratado o que segue.",
    ),
    ("clause", "CLÁUSULA PRIMEIRA – DO OBJETO"),
    (
        "body",
        "O objeto deste contrato é a prestação de serviços de sustentação do sistema de "
        "gestão documental da CONTRATANTE, conforme especificações do Anexo I.",
    ),
    ("clause", "CLÁUSULA SEGUNDA – DO PRAZO DE VIGÊNCIA"),
    (
        "body",
        "O presente contrato vigorará pelo prazo de 24 (vinte e quatro) meses, contados da "
        "data de sua assinatura, podendo ser prorrogado mediante termo aditivo.",
    ),
    ("clause", "CLÁUSULA TERCEIRA – DO PREÇO E DO REAJUSTE"),
    (
        "body",
        "Pelos serviços, a CONTRATANTE pagará à CONTRATADA o valor mensal de R$ 45.000,00 "
        "(quarenta e cinco mil reais), conforme a tabela abaixo.",
    ),
    (
        "table",
        "Item|Descrição|Valor mensal\n1|Sustentação nível 1|R$ 20.000,00\n"
        "2|Sustentação nível 2|R$ 15.000,00\n3|Gestão de incidentes|R$ 10.000,00",
    ),
    ("body", "3.1. Os valores serão reajustados anualmente pela variação do IPCA/IBGE."),
    (
        "body",
        "3.2. O pagamento será efetuado até o 10º (décimo) dia útil do mês subsequente ao da "
        "prestação dos serviços, mediante apresentação da nota fiscal.",
    ),
    ("clause", "CLÁUSULA QUARTA – DAS OBRIGAÇÕES DA CONTRATADA"),
    ("body", FILLER * 4),
    ("body", "4.1. " + FILLER * 3),
    ("body", "4.2. " + FILLER * 3),
    ("body", "4.3. " + FILLER * 4),
    ("clause", "CLÁUSULA QUINTA – DO NÍVEL DE SERVIÇO (SLA)"),
    (
        "body",
        "5.1. Incidentes de severidade 1 deverão ser atendidos em até 2 (duas) horas e "
        "solucionados em até 8 (oito) horas corridas.",
    ),
    (
        "body",
        "Parágrafo único. O descumprimento do SLA sujeitará a CONTRATADA a desconto de 2% "
        "(dois por cento) sobre o valor mensal por ocorrência, limitado a 10% (dez por cento).",
    ),
    ("clause", "CLÁUSULA SEXTA – DA RESCISÃO"),
    (
        "body",
        "A rescisão imotivada por qualquer das partes exigirá aviso prévio de 60 (sessenta) "
        "dias e sujeitará a parte que lhe der causa à multa rescisória equivalente a 3 (três) "
        "mensalidades vigentes.",
    ),
    ("clause", "CLÁUSULA SÉTIMA – DA CONFIDENCIALIDADE"),
    ("body", "7.1. " + FILLER * 3),
    ("body", "7.2. " + FILLER * 5),
    ("clause", "CLÁUSULA OITAVA – DA PROTEÇÃO DE DADOS PESSOAIS"),
    ("body", "8.1. " + FILLER * 4),
    ("body", "8.2. " + FILLER * 4),
    ("body", "8.3. " + FILLER * 4),
    ("clause", "CLÁUSULA NONA – DO FORO"),
    (
        "body",
        "Fica eleito o foro da Comarca de São Paulo/SP para dirimir quaisquer dúvidas "
        "oriundas deste contrato, com renúncia a qualquer outro, por mais privilegiado que seja.",
    ),
]

ADITIVO: list[tuple[str, str]] = [
    ("plain", "PRIMEIRO TERMO ADITIVO AO CONTRATO Nº 042/2026"),
    (
        "body",
        "As partes qualificadas no contrato original resolvem celebrar o presente termo "
        "aditivo, mediante as condições a seguir.",
    ),
    ("plain", "1. DO OBJETO"),
    ("body", "Prorrogar o prazo de vigência do contrato original por mais 12 (doze) meses."),
    ("plain", "2. DO VALOR"),
    ("body", "O valor mensal passa a ser de R$ 47.700,00, já aplicado o reajuste pelo IPCA."),
    ("plain", "3. DA RATIFICAÇÃO"),
    ("body", "Ficam ratificadas as demais cláusulas do contrato original não alteradas."),
]


def _story(spec: list[tuple[str, str]]) -> list[object]:
    styles = {"title": TITLE, "clause": CLAUSE, "body": BODY, "plain": PLAIN_HEADING}
    story: list[object] = []
    for kind, text in spec:
        if kind == "table":
            rows = [line.split("|") for line in text.splitlines()]
            table = RLTable(rows, colWidths=[2 * cm, 9 * cm, 4 * cm])
            table.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
                        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                        ("FONTSIZE", (0, 0), (-1, -1), 9),
                    ]
                )
            )
            story += [table, Spacer(1, 8)]
        else:
            story.append(Paragraph(text, styles[kind]))
    return story


def build(spec: list[tuple[str, str]], path: Path, *, running: bool) -> Path:
    def decorate(canvas: Canvas, doc: SimpleDocTemplate) -> None:
        if not running:
            return
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.drawString(2 * cm, A4[1] - 1.2 * cm, "Contrato nº 042/2026 – Acme Indústria S.A.")
        canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Página {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        topMargin=2.5 * cm,
        bottomMargin=2.5 * cm,
        invariant=1,
        title=path.stem,
    )
    doc.build(_story(spec), onFirstPage=decorate, onLaterPages=decorate)
    return path


def servicos(tmp: Path) -> Path:
    return build(SERVICOS, tmp / "servicos.pdf", running=True)


def aditivo(tmp: Path) -> Path:
    return build(ADITIVO, tmp / "aditivo.pdf", running=False)


def escaneado(tmp: Path) -> Path:
    """Rasteriza o aditivo e embute só a imagem: simula um contrato escaneado."""
    source = aditivo(tmp)
    pdf = pdfium.PdfDocument(str(source))
    image = pdf[0].render(scale=200 / 72).to_pil().convert("L")
    pdf.close()
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    out = tmp / "escaneado.pdf"
    canvas = Canvas(str(out), pagesize=A4, invariant=1)
    from reportlab.lib.utils import ImageReader

    canvas.drawImage(ImageReader(buf), 0, 0, width=A4[0], height=A4[1])
    canvas.showPage()
    canvas.save()
    return out
