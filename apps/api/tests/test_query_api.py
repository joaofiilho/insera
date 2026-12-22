"""``POST /v1/query``: eventos, registro em query_logs e isolamento entre tenants."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from insera_api import create_app
from insera_api.settings import ApiSettings
from insera_core import Chunk, ChunkType, DocumentStatus, TenantContext
from insera_db import register_upload, replace_chunks, set_status, tenant_transaction
from insera_rag import Answerer
from insera_retrieval import HybridRetriever
from insera_storage import MemoryObjectStore
from insera_testing import DatabaseUnderTest, FakeLLM, owner_connect
from sqlalchemy.ext.asyncio import AsyncEngine


async def add_document(engine: AsyncEngine, tenant: uuid.UUID, text: str) -> uuid.UUID:
    document_id = uuid.uuid4()
    async with tenant_transaction(engine, TenantContext(tenant)) as conn:
        await register_upload(
            conn,
            document_id=document_id,
            filename="contrato.pdf",
            mime_type="application/pdf",
            sha256=uuid.uuid4().hex * 2,
            storage_key=f"k/{document_id}",
            size_bytes=1,
        )
        await replace_chunks(
            conn,
            document_id,
            [
                Chunk(
                    ordinal=0,
                    content=text,
                    content_hash="h",
                    page_start=3,
                    page_end=3,
                    section_path=(),
                    chunk_type=ChunkType.TEXT,
                    token_count=5,
                )
            ],
        )
        await set_status(conn, document_id, DocumentStatus.INDEXED)
    return document_id


def client_for(
    database: DatabaseUnderTest, engine: AsyncEngine, llm: FakeLLM | None
) -> httpx.AsyncClient:
    answerer = Answerer(HybridRetriever(engine, None), llm) if llm else None
    app = create_app(
        ApiSettings(database_url=database.app_url), engine, MemoryObjectStore(), answerer
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def events(body: str) -> list[tuple[str, dict[str, Any]]]:
    out = []
    for block in body.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        out.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return out


def logs(database: DatabaseUnderTest, tenant: uuid.UUID) -> list[tuple[Any, ...]]:
    with owner_connect(database) as conn:
        return conn.execute(
            "SELECT status, answer, cardinality(cited_chunk_ids), input_tokens, model"
            " FROM query_logs WHERE tenant_id = %s",
            (tenant,),
        ).fetchall()


@pytest.fixture
async def llm() -> AsyncIterator[FakeLLM]:
    yield FakeLLM("A multa é de 10% [c:1].")


async def test_answers_with_citations_and_logs_the_query(
    database: DatabaseUnderTest,
    app_engine: AsyncEngine,
    make_key: Callable[..., Any],
    llm: FakeLLM,
) -> None:
    acme, beta = make_key(), make_key()
    await add_document(app_engine, acme.tenant_id, "A multa rescisória é de 10% do contrato.")
    await add_document(app_engine, beta.tenant_id, "A multa sigilosa da Beta é de 99%.")
    async with client_for(database, app_engine, llm) as client:
        r = await client.post("/v1/query", json={"question": "Qual a multa?"}, headers=acme.headers)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    got = events(r.text)
    assert got[0][0] == "sources"
    assert got[0][1]["sources"][0]["page_start"] == 3
    name, done = got[-1]
    assert (name, done["status"]) == ("done", "answered")
    assert done["citations"][0]["n"] == 1
    assert "sigilosa" not in llm.prompts[0]
    assert logs(database, acme.tenant_id) == [
        ("answered", "A multa é de 10% [c:1].", 1, 100, "fake-llm")
    ]
    assert logs(database, beta.tenant_id) == []


async def test_model_failure_becomes_an_error_event_and_is_logged(
    database: DatabaseUnderTest, app_engine: AsyncEngine, make_key: Callable[..., Any]
) -> None:
    acme = make_key()
    await add_document(app_engine, acme.tenant_id, "multa")
    async with client_for(database, app_engine, FakeLLM(fail=True)) as client:
        r = await client.post("/v1/query", json={"question": "multa"}, headers=acme.headers)
    assert events(r.text)[-1][0] == "error"
    assert logs(database, acme.tenant_id)[0][0] == "error"


async def test_rejects_wrong_scope_blank_question_and_missing_configuration(
    database: DatabaseUnderTest, app_engine: AsyncEngine, make_key: Callable[..., Any]
) -> None:
    ingest_only, key = make_key(scopes=("ingest",)), make_key()
    async with client_for(database, app_engine, FakeLLM()) as client:
        body = {"question": "multa"}
        assert (await client.post("/v1/query", json=body)).status_code == 401
        r = await client.post("/v1/query", json=body, headers=ingest_only.headers)
        assert r.status_code == 403
        r = await client.post("/v1/query", json={"question": "  "}, headers=key.headers)
        assert r.status_code == 422
    async with client_for(database, app_engine, None) as client:
        r = await client.post("/v1/query", json={"question": "multa"}, headers=key.headers)
        assert r.status_code == 503
