"""Fábrica da aplicação FastAPI."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from insera_core import ObjectStore
from insera_db import create_engine, verify_app_role
from insera_embeddings import VoyageEmbeddings, VoyageReranker
from insera_llm import AnthropicLLM
from insera_rag import Answerer, QueryPlanner
from insera_retrieval import HybridRetriever
from insera_storage import S3ObjectStore, S3Settings
from sqlalchemy.ext.asyncio import AsyncEngine

from insera_api.documents import router as documents_router
from insera_api.query import router as query_router
from insera_api.settings import ApiSettings

log = logging.getLogger(__name__)

# Folga para os cabeçalhos do multipart em torno do arquivo.
_MULTIPART_OVERHEAD = 64 * 1024


def create_app(
    settings: ApiSettings,
    engine: AsyncEngine,
    store: ObjectStore,
    answerer: Answerer | None = None,
) -> FastAPI:
    app = FastAPI(title="Insera API", version="0.1.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.store = store
    app.state.answerer = answerer

    @app.middleware("http")
    async def reject_oversized(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        # Recusa antes de ler o corpo. Sem Content-Length (chunked), o limite é
        # aplicado durante a leitura no endpoint.
        length = request.headers.get("content-length")
        if length and length.isdigit():
            if int(length) > settings.max_upload_bytes + _MULTIPART_OVERHEAD:
                return JSONResponse({"detail": "arquivo acima do limite"}, status_code=413)
        return await call_next(request)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(documents_router)
    app.include_router(query_router)
    return app


def build_answerer(
    settings: ApiSettings, engine: AsyncEngine
) -> tuple[Answerer | None, list[Callable[[], Awaitable[None]]]]:
    """O respondedor e o que precisa ser fechado junto com a aplicação."""
    if settings.anthropic_api_key is None:
        log.warning("sem chave da Anthropic: /v1/query desligado")
        return None, []
    closers: list[Callable[[], Awaitable[None]]] = []
    embedder = reranker = None
    if settings.embeddings_enabled:
        if settings.voyage_api_key is None:
            raise ValueError(
                "defina INSERA_VOYAGE_API_KEY, ou INSERA_EMBEDDINGS_ENABLED=false"
                " para consultar só por busca lexical"
            )
        key = settings.voyage_api_key.get_secret_value()
        embedder = VoyageEmbeddings(key, model=settings.embedding_model, max_attempts=3)
        closers.append(embedder.aclose)
        if settings.rerank_model:
            reranker = VoyageReranker(key, model=settings.rerank_model)
            closers.append(reranker.aclose)
    api_key = settings.anthropic_api_key.get_secret_value()
    llm = AnthropicLLM(api_key, model=settings.llm_model, effort=settings.llm_effort)
    closers.append(llm.aclose)
    planner = None
    if settings.planner_enabled:
        planner_llm = AnthropicLLM(api_key, model=settings.planner_model, effort="low")
        closers.append(planner_llm.aclose)
        planner = QueryPlanner(planner_llm)
    retriever = HybridRetriever(engine, embedder, reranker=reranker)
    return Answerer(retriever, llm, planner), closers


def build_production_app() -> FastAPI:
    """Usado pelo uvicorn: ``uvicorn insera_api.app:build_production_app --factory``."""
    settings = ApiSettings()  # type: ignore[call-arg]
    engine = create_engine(settings.database_url, pool_size=10)
    store = S3ObjectStore(
        S3Settings(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            region=settings.s3_region,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
        )
    )
    answerer, closers = build_answerer(settings, engine)
    app = create_app(settings, engine, store, answerer)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await verify_app_role(engine)
        yield
        for close in closers:
            await close()
        await engine.dispose()

    app.router.lifespan_context = lifespan
    return app
