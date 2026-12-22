"""Avaliação de retrieval no golden set: recall@k e MRR, separados da ingestão.

Indexa o acervo num tenant temporário (mesmo parser, chunker, tabela e SQL de
busca da aplicação), confere se cada trecho citado existe no índice e só então
mede a busca. Um trecho ausente do índice é falha de ingestão, não de retrieval.

    uv run python eval/recall.py --pdfs <pasta> --modo lexical
    uv run python eval/recall.py --pdfs <pasta> --out eval/baseline/hibrido.json

Precisa de um banco migrado: INSERA_DATABASE_OWNER_URL (cria e apaga o tenant
temporário) e INSERA_DATABASE_URL (papel da aplicação, sob RLS). Os modos
``hybrid`` e ``vector`` precisam de INSERA_VOYAGE_API_KEY.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import pickle
import sys
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

import psycopg
from insera_core import Chunk, DocumentStatus, EmbeddingProvider, TenantContext
from insera_db import (
    SearchHit,
    create_engine,
    register_upload,
    replace_chunks,
    set_status,
    tenant_transaction,
    verify_app_role,
)
from insera_embeddings import VoyageEmbeddings, VoyageReranker
from insera_ingestion import (
    PARSER_VERSION,
    ChunkerConfig,
    ParsedDocument,
    PlumberPdfParser,
    StructuralChunker,
    TesseractOcr,
    contextual_text,
)
from insera_retrieval import HybridRetriever, RetrievalConfig
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).with_name("golden")))
from validar import carregar, normalizar  # noqa: E402

GATE_RECALL = 0.90
MODOS = ("hybrid", "vector", "lexical")


@dataclass(frozen=True)
class Fonte:
    documento: str
    pagina: int
    trecho: str

    def em(self, documento: str, inicio: int, fim: int, conteudo: str) -> bool:
        return (
            documento == self.documento
            and inicio <= self.pagina <= fim
            and normalizar(self.trecho) in normalizar(conteudo)
        )


def diagnosticar(fonte: Fonte, chunks: Sequence[Chunk]) -> str | None:
    """None se algum chunk contém o trecho na página; senão, onde a ingestão falhou."""
    if any(fonte.em(fonte.documento, c.page_start, c.page_end, c.content) for c in chunks):
        return None
    trecho = normalizar(fonte.trecho)
    if any(trecho in normalizar(c.content) for c in chunks):
        return "trecho indexado com outra página"
    if trecho in normalizar("".join(c.content for c in chunks)):
        return "trecho partido entre chunks"
    return "trecho ausente do índice"


def posicao(fonte: Fonte, hits: Sequence[SearchHit], nomes: dict[uuid.UUID, str]) -> int | None:
    """Posição (a partir de 1) do primeiro resultado que contém a fonte."""
    for i, h in enumerate(hits, 1):
        if fonte.em(nomes[h.document_id], h.page_start, h.page_end, h.content):
            return i
    return None


def resumir(perguntas: Sequence[dict[str, Any]], ks: Sequence[int]) -> dict[str, float]:
    """recall@k exige todas as fontes da pergunta no top-k (uma comparação precisa
    dos dois lados). MRR usa a primeira fonte encontrada."""
    total = len(perguntas)
    out: dict[str, float] = {}
    for k in ks:
        ok = sum(all(p is not None and p <= k for p in q["posicoes"]) for q in perguntas)
        out[f"recall@{k}"] = ok / total
    out["mrr"] = (
        sum(max((1 / p for p in q["posicoes"] if p is not None), default=0.0) for q in perguntas)
        / total
    )
    return out


def percentil(valores: Sequence[float], p: float) -> float:
    ordenados = sorted(valores)
    return ordenados[max(0, math.ceil(p * len(ordenados)) - 1)]


class CachedEmbeddings:
    """Evita pagar (e esperar o rate limit) de novo por chunks já vetorizados.

    Só documentos são cacheados: a latência das perguntas precisa ser real.
    """

    def __init__(self, inner: EmbeddingProvider, path: Path) -> None:
        self.inner = inner
        self.path = path
        self.cache: dict[str, list[float]] = json.loads(path.read_text()) if path.is_file() else {}

    @property
    def model(self) -> str:
        return self.inner.model

    async def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        keys = [hashlib.sha256(f"{self.model}\0{t}".encode()).hexdigest() for t in texts]
        missing = {k: t for k, t in zip(keys, texts, strict=True) if k not in self.cache}
        if missing:
            vectors = await self.inner.embed_documents(list(missing.values()))
            self.cache.update(zip(missing, vectors, strict=True))
            self.path.write_text(json.dumps(self.cache))
        return [self.cache[k] for k in keys]

    async def embed_query(self, text: str) -> list[float]:
        return await self.inner.embed_query(text)


def extrair(pdf: Path, sha256: str, cache: Path) -> ParsedDocument:
    """OCR é lento; o resultado do parser é reaproveitado entre experimentos."""
    arquivo = cache / f"{sha256}-{PARSER_VERSION}.pickle"
    if arquivo.is_file():
        doc: ParsedDocument = pickle.loads(arquivo.read_bytes())  # noqa: S301 - cache próprio
        return doc
    doc = PlumberPdfParser(TesseractOcr()).parse(pdf)
    arquivo.write_bytes(pickle.dumps(doc))
    return doc


def _owner(sql: str, params: tuple[object, ...]) -> None:
    url = make_url(os.environ["INSERA_DATABASE_OWNER_URL"]).set(drivername="postgresql")
    with psycopg.connect(url.render_as_string(hide_password=False)) as conn:
        conn.execute(sql, params)


async def avaliar(args: argparse.Namespace) -> dict[str, Any]:
    golden = carregar()
    args.cache.mkdir(parents=True, exist_ok=True)

    voyage = None
    embedder: CachedEmbeddings | None = None
    if args.modo != "lexical":
        key = os.environ.get("INSERA_VOYAGE_API_KEY") or os.environ.get("VOYAGE_API_KEY")
        if not key:
            sys.exit(f"modo {args.modo} precisa de INSERA_VOYAGE_API_KEY")
        voyage = VoyageEmbeddings(
            key,
            model=args.modelo,
            # Sem forma de pagamento os limites por minuto são baixos: insiste mais.
            max_attempts=15,
            max_batch_tokens=int(os.environ.get("INSERA_EMBEDDING_BATCH_TOKENS", "100000")),
        )
        embedder = CachedEmbeddings(voyage, args.cache / f"embeddings-{args.modelo}.json")

    reranker = None
    if args.rerank:
        key = os.environ.get("INSERA_VOYAGE_API_KEY") or os.environ.get("VOYAGE_API_KEY")
        if not key:
            sys.exit("--rerank precisa de INSERA_VOYAGE_API_KEY")
        reranker = VoyageReranker(key, model=args.rerank_modelo, max_attempts=15)

    engine = create_engine(os.environ["INSERA_DATABASE_URL"])
    await verify_app_role(engine)
    tenant = TenantContext(uuid.uuid4())
    _owner(
        "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, 'avaliação')",
        (tenant.tenant_id, f"eval-{tenant.tenant_id.hex[:12]}"),
    )
    try:
        nomes: dict[uuid.UUID, str] = {}
        indexado: dict[str, list[Chunk]] = {}
        chunker = StructuralChunker(ChunkerConfig(max_tokens=args.max_tokens))
        for chave, doc in golden["documentos"].items():
            pdf = args.pdfs / doc["arquivo"]
            if not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != doc["sha256"]:
                sys.exit(f"{chave}: arquivo ausente ou diferente do golden set: {pdf}")
            chunks = chunker.chunk(extrair(pdf, doc["sha256"], args.cache))
            if not args.cabecalho:
                chunks = [replace(c, context="") for c in chunks]
            indexado[chave] = chunks
            vetores = None
            if embedder is not None:
                textos = [
                    contextual_text(c, doc["arquivo"]) if args.cabecalho else c.content
                    for c in chunks
                ]
                vetores = await embedder.embed_documents(textos)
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
                    size_bytes=pdf.stat().st_size,
                )
                await replace_chunks(
                    conn,
                    document_id,
                    chunks,
                    embeddings=vetores,
                    embedding_model=embedder.model if embedder else None,
                )
                await set_status(conn, document_id, DocumentStatus.INDEXED)

        config = RetrievalConfig(
            top_k=args.top_k,
            vector_candidates=0 if args.modo == "lexical" else args.candidatos,
            lexical_candidates=0 if args.modo == "vector" else args.candidatos,
            lexical_weight=args.peso_lexical,
            rrf_k=args.rrf_k,
            rerank_candidates=args.rerank_candidatos,
        )
        retriever = HybridRetriever(engine, embedder, config, reranker)
        perguntas: list[dict[str, Any]] = []
        latencias: list[float] = []
        for p in golden["perguntas"]:
            if p["sem_resposta"]:
                continue  # recusa é medida na geração (M3)
            fontes = [Fonte(f["documento"], f["pagina"], f["trecho"]) for f in p["fontes"]]
            r = await retriever.retrieve(tenant, p["pergunta"])
            if reranker is not None and r.hits and not r.reranked:
                sys.exit(f"{p['id']}: o reranker falhou; a medição não vale sem ele")
            latencias.append(r.embed_ms + r.search_ms + r.rerank_ms)
            perguntas.append(
                {
                    "id": p["id"],
                    "tipo": p["tipo"],
                    "posicoes": [posicao(f, r.hits, nomes) for f in fontes],
                    "ingestao": [diagnosticar(f, indexado[f.documento]) for f in fontes],
                    "fontes": [f"{f.documento} p.{f.pagina}" for f in fontes],
                }
            )
    finally:
        _owner("DELETE FROM tenants WHERE id = %s", (tenant.tenant_id,))
        await engine.dispose()
        if voyage is not None:
            await voyage.aclose()
        if reranker is not None:
            await reranker.aclose()

    ks = sorted({5, args.top_k, 20} if args.top_k >= 20 else {5, args.top_k})
    integras = [q for q in perguntas if not any(q["ingestao"])]
    return {
        "config": {
            "modo": args.modo,
            "modelo": None if args.modo == "lexical" else args.modelo,
            "max_tokens": args.max_tokens,
            "cabecalho": args.cabecalho,
            "parser": PARSER_VERSION,
            "reranker": args.rerank_modelo if args.rerank else None,
            **asdict(config),
        },
        "chunks": sum(len(c) for c in indexado.values()),
        "perguntas_avaliadas": len(perguntas),
        "falhas_de_ingestao": len(perguntas) - len(integras),
        "metricas": resumir(perguntas, ks),
        "metricas_sem_falhas_de_ingestao": resumir(integras, ks) if integras else {},
        "latencia_ms": {
            "p50": round(percentil(latencias, 0.5), 1),
            "p95": round(percentil(latencias, 0.95), 1),
        },
        "perguntas": perguntas,
    }


def imprimir(rel: dict[str, Any], base: dict[str, Any] | None) -> None:
    k = rel["config"]["top_k"]
    for q in rel["perguntas"]:
        if all(p is not None for p in q["posicoes"]):
            continue
        for fonte, pos, falha in zip(q["fontes"], q["posicoes"], q["ingestao"], strict=True):
            if pos is None:
                motivo = f"INGESTÃO: {falha}" if falha else "retrieval"
                print(f"{q['id']} ({q['tipo']}): {fonte} fora do top-{k} [{motivo}]")
    print(
        f"\n{rel['config']['modo']}: {rel['perguntas_avaliadas']} perguntas, {rel['chunks']}"
        f" chunks, {rel['falhas_de_ingestao']} com falha de ingestão"
    )
    for nome, valor in rel["metricas"].items():
        delta = ""
        if base and nome in base["metricas"]:
            delta = f"  ({valor - base['metricas'][nome]:+.3f} vs. baseline)"
        print(f"  {nome:10} {valor:.3f}{delta}")
    print(f"  latência   p50 {rel['latencia_ms']['p50']} ms, p95 {rel['latencia_ms']['p95']} ms")


def main() -> int:
    ap = argparse.ArgumentParser(description="Recall do retrieval no golden set.")
    ap.add_argument("--pdfs", type=Path, required=True)
    ap.add_argument("--modo", choices=MODOS, default="hybrid")
    ap.add_argument("--modelo", default="voyage-4")
    ap.add_argument("--max-tokens", type=int, default=500)
    ap.add_argument("--sem-cabecalho", dest="cabecalho", action="store_false")
    ap.add_argument("--top-k", type=int, default=12)
    ap.add_argument("--candidatos", type=int, default=40)
    ap.add_argument("--peso-lexical", type=float, default=1.0)
    ap.add_argument("--rrf-k", type=int, default=60)
    ap.add_argument("--rerank", action="store_true", help="reordena com o reranker da Voyage")
    ap.add_argument("--rerank-modelo", default="rerank-3")
    ap.add_argument("--rerank-candidatos", type=int, default=40)
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "insera-eval")
    ap.add_argument("--out", type=Path, help="grava o relatório em JSON")
    ap.add_argument("--baseline", type=Path, help="relatório anterior para comparar")
    args = ap.parse_args()
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")

    rel = asyncio.run(avaliar(args))
    base = json.loads(args.baseline.read_text()) if args.baseline else None
    imprimir(rel, base)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(rel, ensure_ascii=False, indent=1) + "\n")

    # O gate é do retrieval híbrido com a configuração do produto.
    if args.modo != "hybrid" or args.top_k != 12:
        print("gate do M2: não se aplica a esta configuração")
        return 0
    passou = rel["metricas"]["recall@12"] >= GATE_RECALL
    print(f"gate do M2 (recall@12 >= {GATE_RECALL:.0%}): {'PASSOU' if passou else 'NÃO PASSOU'}")
    return 0 if passou else 1


if __name__ == "__main__":
    sys.exit(main())
