"""Banco de teste efêmero com papéis realistas.

O teste não usa superusuário para a aplicação nem para o dono do schema, porque
superusuário ignora RLS e mascararia exatamente o que queremos verificar.

INSERA_TEST_ADMIN_URL aponta para um Postgres com pgvector, com um papel
administrador (padrão: postgres local). O banco e os papéis de teste são
criados e removidos pela fixture.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from insera_api import create_app
from insera_api.keys import generate_api_key
from insera_api.settings import ApiSettings
from insera_db import create_engine
from insera_storage import MemoryObjectStore
from psycopg import sql
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine

ADMIN_URL = os.environ.get(
    "INSERA_TEST_ADMIN_URL", "postgresql+psycopg://postgres@localhost:5432/postgres"
)
OWNER_ROLE = "insera_test_owner"
APP_ROLE = "insera_test_app"
PASSWORD = "insera-test-only"
ALEMBIC_INI = Path(__file__).resolve().parents[3] / "db" / "alembic.ini"


def _libpq(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def _with(url: str, *, user: str, password: str | None, database: str) -> str:
    return (
        make_url(url)
        .set(username=user, password=password, database=database)
        .render_as_string(hide_password=False)
    )


@dataclass(frozen=True)
class Seed:
    tenant_a: uuid.UUID
    tenant_b: uuid.UUID
    doc_a: uuid.UUID
    doc_b: uuid.UUID


@dataclass(frozen=True)
class DatabaseUnderTest:
    admin_url: str
    owner_url: str
    app_url: str
    seed: Seed


def _ensure_role(cur: psycopg.Cursor[tuple[object, ...]], name: str, extra: str = "") -> None:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,))
    if cur.fetchone() is None:
        cur.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} " + extra).format(
                sql.Identifier(name), sql.Literal(PASSWORD)
            )
        )


@pytest.fixture(scope="session")
def database() -> Iterator[DatabaseUnderTest]:
    db_name = f"insera_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(_libpq(ADMIN_URL), autocommit=True) as admin:
        with admin.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'insera_app'")
            if cur.fetchone() is None:
                cur.execute("CREATE ROLE insera_app NOLOGIN")
            _ensure_role(cur, OWNER_ROLE)
            _ensure_role(cur, APP_ROLE, "IN ROLE insera_app")
            cur.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(db_name), sql.Identifier(OWNER_ROLE)
                )
            )
    admin_db_url = _with(
        ADMIN_URL,
        user=make_url(ADMIN_URL).username or "postgres",
        password=make_url(ADMIN_URL).password,
        database=db_name,
    )
    # pgvector não é extensão "trusted": quem cria é o administrador.
    with psycopg.connect(_libpq(admin_db_url), autocommit=True) as admin:
        admin.execute("CREATE EXTENSION IF NOT EXISTS vector")
        admin.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
        admin.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(OWNER_ROLE)))

    owner_url = _with(ADMIN_URL, user=OWNER_ROLE, password=PASSWORD, database=db_name)
    app_url = _with(ADMIN_URL, user=APP_ROLE, password=PASSWORD, database=db_name)

    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", owner_url.replace("%", "%%"))
    command.upgrade(cfg, "head")

    seed = _seed(owner_url)
    try:
        yield DatabaseUnderTest(admin_db_url, owner_url, app_url, seed)
    finally:
        with psycopg.connect(_libpq(ADMIN_URL), autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name))
            )


def _seed(owner_url: str) -> Seed:
    """Dois tenants com um documento cada, inseridos como dono do schema."""
    with psycopg.connect(_libpq(owner_url)) as conn:
        ta, tb = uuid.uuid4(), uuid.uuid4()
        da, db = uuid.uuid4(), uuid.uuid4()
        conn.execute(
            "INSERT INTO tenants (id, slug, name)"
            " VALUES (%s, 'acme', 'Acme'), (%s, 'beta', 'Beta')",
            (ta, tb),
        )
        for tenant, doc, name in ((ta, da, "contrato-acme.pdf"), (tb, db, "contrato-beta.pdf")):
            conn.execute(
                "INSERT INTO documents (id, tenant_id, filename, mime_type, sha256, storage_key)"
                " VALUES (%s, %s, %s, 'application/pdf', %s, %s)",
                (doc, tenant, name, uuid.uuid4().hex * 2, f"tenants/{tenant}/documents/{doc}"),
            )
        conn.execute(
            "INSERT INTO api_keys (tenant_id, prefix, key_hash) VALUES"
            " (%s, 'ins_test_acme', 'hash-a'), (%s, 'ins_test_beta', 'hash-b')",
            (ta, tb),
        )
        conn.execute(
            "INSERT INTO api_keys (tenant_id, prefix, key_hash, revoked_at)"
            " VALUES (%s, 'ins_test_revoked', 'hash-r', now())",
            (ta,),
        )
    return Seed(ta, tb, da, db)


@pytest.fixture(scope="session")
async def app_engine(database: DatabaseUnderTest) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database.app_url, pool_size=2)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def owner_engine(database: DatabaseUnderTest) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database.owner_url, pool_size=1)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def admin_engine(database: DatabaseUnderTest) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(database.admin_url, pool_size=1)
    yield engine
    await engine.dispose()


def owner_connect(database: DatabaseUnderTest) -> psycopg.Connection[tuple[object, ...]]:
    """Conexão como dono do schema: ignora RLS (sem FORCE). Só para preparar cenários."""
    return psycopg.connect(_libpq(database.owner_url), autocommit=True)


@pytest.fixture
def new_tenant(database: DatabaseUnderTest) -> Callable[[], uuid.UUID]:
    """Cria um tenant novo por chamada, para testes que gravam dados."""

    def make() -> uuid.UUID:
        tenant = uuid.uuid4()
        with owner_connect(database) as conn:
            conn.execute(
                "INSERT INTO tenants (id, slug, name) VALUES (%s, %s, %s)",
                (tenant, f"t-{tenant.hex[:12]}", "Tenant de teste"),
            )
        return tenant

    return make


@pytest.fixture
def empty_queue(database: DatabaseUnderTest) -> None:
    """Esvazia a fila global, para que o worker só veja os jobs do próprio teste."""
    with owner_connect(database) as conn:
        conn.execute("DELETE FROM jobs")


# API ------------------------------------------------------------------------


@dataclass(frozen=True)
class TenantKey:
    tenant_id: uuid.UUID
    key: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"}


@pytest.fixture
def make_key(
    database: DatabaseUnderTest, new_tenant: Callable[[], uuid.UUID]
) -> Callable[..., TenantKey]:
    def make(
        tenant: uuid.UUID | None = None,
        scopes: tuple[str, ...] = ("ingest", "query"),
        revoked: bool = False,
    ) -> TenantKey:
        tenant = tenant or new_tenant()
        new = generate_api_key()
        with owner_connect(database) as conn:
            conn.execute(
                "INSERT INTO api_keys (tenant_id, prefix, key_hash, scopes, revoked_at)"
                " VALUES (%s, %s, %s, %s, CASE WHEN %s THEN now() END)",
                (tenant, new.prefix, new.key_hash, list(scopes), revoked),
            )
        return TenantKey(tenant, new.key)

    return make


@pytest.fixture
def store() -> MemoryObjectStore:
    return MemoryObjectStore()


@pytest.fixture
def app(database: DatabaseUnderTest, app_engine: AsyncEngine, store: MemoryObjectStore) -> FastAPI:
    settings = ApiSettings(database_url=database.app_url, max_upload_mb=2)
    return create_app(settings, app_engine, store)


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
