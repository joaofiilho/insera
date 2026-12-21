"""Ingestão: parsing de PDF e chunking estrutural de contratos."""

from insera_ingestion.chunker import (
    ChunkerConfig,
    StructuralChunker,
    approx_tokens,
    contextual_text,
    document_context,
    split_sentences,
)
from insera_ingestion.model import Line, ParsedDocument, ParsedPage, ParseError, Table
from insera_ingestion.ocr import OcrEngine, TesseractOcr
from insera_ingestion.parser import PARSER_VERSION, PdfParser, PlumberPdfParser

__all__ = [
    "PARSER_VERSION",
    "ChunkerConfig",
    "Line",
    "OcrEngine",
    "ParseError",
    "ParsedDocument",
    "ParsedPage",
    "PdfParser",
    "PlumberPdfParser",
    "StructuralChunker",
    "Table",
    "TesseractOcr",
    "approx_tokens",
    "contextual_text",
    "document_context",
    "split_sentences",
]
