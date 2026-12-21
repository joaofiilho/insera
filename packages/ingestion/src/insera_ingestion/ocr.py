"""OCR de fallback, acionado por página quando o PDF não tem texto extraível."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Protocol

import pypdfium2 as pdfium
import pytesseract


class OcrEngine(Protocol):
    def available(self) -> bool: ...

    def page_text(self, pdf_path: Path, page_index: int) -> str: ...


class TesseractOcr:
    """Tesseract local, renderizando a página com pdfium (licença BSD/Apache).

    300 dpi é o ponto em que o Tesseract atinge a acurácia nominal em texto de
    corpo 10-12 pt; acima disso o custo cresce sem ganho relevante.
    """

    def __init__(self, lang: str = "por", dpi: int = 300) -> None:
        self.lang = lang
        self.dpi = dpi
        # O Tesseract usa OpenMP e, em container com poucos núcleos, as threads
        # disputam CPU e a chamada chega a travar. O worker já paraleliza por
        # processo, então uma thread por chamada é o suficiente.
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")

    def available(self) -> bool:
        if shutil.which("tesseract") is None:
            return False
        try:
            return self.lang in pytesseract.get_languages(config="")
        except pytesseract.TesseractError:
            return False

    def page_text(self, pdf_path: Path, page_index: int) -> str:
        pdf = pdfium.PdfDocument(str(pdf_path))
        try:
            image = pdf[page_index].render(scale=self.dpi / 72).to_pil()
        finally:
            pdf.close()
        text: str = pytesseract.image_to_string(image, lang=self.lang)
        return text
