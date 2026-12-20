"""Fábrica da aplicação FastAPI."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from insera_core import ObjectStore
from insera_db import create_engine, verify_app_role
from insera_storage import S3ObjectStore, S3Settings
from sqlalchemy.ext.asyncio import AsyncEngine

from insera_api.documents import router as documents_router
from insera_api.settings import ApiSettings

# Folga para os cabeçalhos do multipart em torno do arquivo.
_MULTIPART_OVERHEAD = 64 * 1024


def create_app(settings: ApiSettings, engine: AsyncEngine, store: ObjectStore) -> FastAPI:
    app = FastAPI(title="Insera API", version="0.1.0")
    app.state.settings = settings
    app.state.engine = engine
    app.state.store = store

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
    return app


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
    app = create_app(settings, engine, store)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        await verify_app_role(engine)
        yield
        await engine.dispose()

    app.router.lifespan_context = lifespan
    return app
