"""Índice do acervo piloto congelado em arquivo: chunks e vetores.

O CI não tem os PDFs nem OCR. O índice é gerado onde eles estão, com o parser, o
chunker e o modelo de embedding da aplicação, e a avaliação o carrega num tenant
temporário. Regerar quando mudar parser, chunker ou modelo:

    uv run python eval/acervo.py --pdfs <pasta> --out eval/indice/acervo.json.gz
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import gzip
import json
import os
import struct
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from insera_core import Chunk, ChunkType, DocumentStatus, TenantContext
from insera_db import register_upload, replace_chunks, set_status, tenant_transaction
from insera_embeddings import VoyageEmbeddings
from insera_ingestion import PARSER_VERSION, StructuralChunker, contextual_text
from sqlalchemy.ext.asyncio import AsyncEngine

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).with_name("golden")))
from recall import extrair  # noqa: E402
from validar import carregar  # noqa: E402

INDICE = Path(__file__).with_name("indice") / "acervo.json.gz"


def codificar(vetor: Sequence[float]) -> str:
    """float16, a mesma precisão da coluna halfvec: nada se perde."""
    return base64.b64encode(struct.pack(f"<{len(vetor)}e", *vetor)).decode()


def decodificar(dados: str) -> list[float]:
    bruto = base64.b64decode(dados)
    return list(struct.unpack(f"<{len(bruto) // 2}e", bruto))


def _chunk(c: dict[str, Any]) -> Chunk:
    return Chunk(
        ordinal=c["ordinal"],
        content=c["content"],
        content_hash=c["content_hash"],
        page_start=c["page_start"],
        page_end=c["page_end"],
        section_path=tuple(c["section_path"]),
        chunk_type=ChunkType(c["chunk_type"]),
        token_count=c["token_count"],
        context=c["context"],
    )


async def carregar_indice(
    engine: AsyncEngine, tenant: TenantContext, path: Path = INDICE
) -> dict[uuid.UUID, str]:
    """Insere o índice no tenant; devolve document_id -> chave do golden set."""
    indice = json.loads(gzip.decompress(path.read_bytes()))
    golden = carregar()["documentos"]
    if {k: d["sha256"] for k, d in indice["documentos"].items()} != {
        k: d["sha256"] for k, d in golden.items()
    }:
        sys.exit("o índice não corresponde aos documentos do golden set: regere com acervo.py")
    nomes: dict[uuid.UUID, str] = {}
    for chave, doc in indice["documentos"].items():
        document_id = uuid.uuid4()
        nomes[document_id] = chave
        async with tenant_transaction(engine, tenant) as conn:
            await register_upload(
                conn,
                document_id=document_id,
                filename=doc["arquivo"],
                mime_type="application/pdf",
                sha256=doc["sha256"],
                storage_key=f"eval/{document_id}",
                size_bytes=doc["bytes"],
            )
            await replace_chunks(
                conn,
                document_id,
                [_chunk(c) for c in doc["chunks"]],
                embeddings=[decodificar(c["embedding"]) for c in doc["chunks"]],
                embedding_model=indice["modelo"],
            )
            await set_status(conn, document_id, DocumentStatus.INDEXED)
    return nomes


async def gerar(pdfs: Path, out: Path, modelo: str, cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    voyage = VoyageEmbeddings(os.environ["INSERA_VOYAGE_API_KEY"], model=modelo, max_attempts=15)
    documentos: dict[str, Any] = {}
    try:
        for chave, doc in carregar()["documentos"].items():
            pdf = pdfs / doc["arquivo"]
            chunks = StructuralChunker().chunk(extrair(pdf, doc["sha256"], cache))
            vetores = await voyage.embed_documents(
                [contextual_text(c, doc["arquivo"]) for c in chunks]
            )
            documentos[chave] = {
                "arquivo": doc["arquivo"],
                "sha256": doc["sha256"],
                "bytes": pdf.stat().st_size,
                "chunks": [
                    {
                        "ordinal": c.ordinal,
                        "content": c.content,
                        "content_hash": c.content_hash,
                        "page_start": c.page_start,
                        "page_end": c.page_end,
                        "section_path": list(c.section_path),
                        "chunk_type": c.chunk_type.value,
                        "token_count": c.token_count,
                        "context": c.context,
                        "embedding": codificar(v),
                    }
                    for c, v in zip(chunks, vetores, strict=True)
                ],
            }
            print(f"{chave}: {len(chunks)} chunks", flush=True)
    finally:
        await voyage.aclose()
    out.parent.mkdir(parents=True, exist_ok=True)
    dados = {"parser": PARSER_VERSION, "modelo": modelo, "documentos": documentos}
    out.write_bytes(gzip.compress(json.dumps(dados, ensure_ascii=False).encode(), mtime=0))


def main() -> None:
    ap = argparse.ArgumentParser(description="Gera o índice congelado do acervo piloto.")
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=INDICE)
    ap.add_argument("--modelo", default="voyage-4")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "insera-eval")
    args = ap.parse_args()
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    asyncio.run(gerar(args.pdfs, args.out, args.modelo, args.cache))


if __name__ == "__main__":
    main()
