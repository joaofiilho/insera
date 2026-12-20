"""Isolamento entre tenants garantido pelo Postgres, não só pela aplicação.

Critério da Fase 2 antecipado para o MVP: dois tenants no mesmo banco sem
vazamento de dados, inclusive quando o código da aplicação erra.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from insera_core import TenantContext
from insera_db import UnsafeDatabaseRoleError, tenant_transaction, verify_app_role
from insera_testing import DatabaseUnderTest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine


async def _documents(engine: AsyncEngine, tenant: uuid.UUID) -> list[str]:
    async with tenant_transaction(engine, TenantContext(tenant)) as conn:
        rows = await conn.execute(text("SELECT filename FROM documents ORDER BY filename"))
        return [r.filename for r in rows]


async def test_each_tenant_reads_only_its_documents(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    seed = database.seed
    assert await _documents(app_engine, seed.tenant_a) == ["contrato-acme.pdf"]
    assert await _documents(app_engine, seed.tenant_b) == ["contrato-beta.pdf"]


async def test_query_without_tenant_fails_closed(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="app.tenant_id não definido"):
            await conn.execute(text("SELECT count(*) FROM documents"))


async def test_filter_by_other_tenant_id_returns_nothing(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    """Um bug que filtra pelo tenant errado não expõe dados do outro tenant."""
    seed = database.seed
    async with tenant_transaction(app_engine, TenantContext(seed.tenant_a)) as conn:
        rows = await conn.execute(
            text("SELECT id FROM documents WHERE tenant_id = :t OR id = :d"),
            {"t": seed.tenant_b, "d": seed.doc_b},
        )
        assert rows.all() == []


async def test_insert_into_other_tenant_is_rejected(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    seed = database.seed
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with tenant_transaction(app_engine, TenantContext(seed.tenant_a)) as conn:
            await conn.execute(
                text(
                    "INSERT INTO documents (tenant_id, filename, mime_type, sha256, storage_key)"
                    " VALUES (:t, 'x.pdf', 'application/pdf', :h, 'k')"
                ),
                {"t": seed.tenant_b, "h": "0" * 64},
            )


async def test_moving_row_to_other_tenant_is_rejected(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    seed = database.seed
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with tenant_transaction(app_engine, TenantContext(seed.tenant_a)) as conn:
            await conn.execute(
                text("UPDATE documents SET tenant_id = :b WHERE id = :d"),
                {"b": seed.tenant_b, "d": seed.doc_a},
            )


async def test_chunk_cannot_reference_document_of_other_tenant(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    """A FK composta (tenant_id, document_id) bloqueia referência cruzada."""
    seed = database.seed
    with pytest.raises(IntegrityError, match="chunks_tenant_id_document_id_fkey"):
        async with tenant_transaction(app_engine, TenantContext(seed.tenant_a)) as conn:
            await conn.execute(
                text(
                    "INSERT INTO chunks (tenant_id, document_id, ordinal, content, content_hash,"
                    " page_start, page_end, token_count)"
                    " VALUES (:t, :d, 0, 'x', 'h', 1, 1, 1)"
                ),
                {"t": seed.tenant_a, "d": seed.doc_b},
            )


async def test_tenant_setting_does_not_outlive_transaction(
    database: DatabaseUnderTest,
) -> None:
    """Com uma única conexão no pool, a próxima transação não herda o tenant anterior."""
    from insera_db import create_engine

    engine = create_engine(database.app_url, pool_size=1)
    try:
        assert await _documents(engine, database.seed.tenant_a) == ["contrato-acme.pdf"]
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError, match="app.tenant_id não definido"):
                await conn.execute(text("SELECT count(*) FROM documents"))
    finally:
        await engine.dispose()


async def test_tenant_sees_only_its_own_tenant_row(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    async with tenant_transaction(app_engine, TenantContext(database.seed.tenant_a)) as conn:
        slugs = (await conn.execute(text("SELECT slug FROM tenants"))).scalars().all()
    assert slugs == ["acme"]


async def test_resolve_api_key_without_tenant(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    async with app_engine.connect() as conn:
        found = (
            await conn.execute(
                text("SELECT tenant_id FROM insera_resolve_api_key('ins_test_beta')")
            )
        ).scalar_one()
        revoked = (
            await conn.execute(text("SELECT * FROM insera_resolve_api_key('ins_test_revoked')"))
        ).all()
    assert found == database.seed.tenant_b
    assert revoked == []


async def test_api_keys_table_is_not_readable_across_tenants(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    async with tenant_transaction(app_engine, TenantContext(database.seed.tenant_a)) as conn:
        prefixes = (
            (await conn.execute(text("SELECT prefix FROM api_keys ORDER BY prefix")))
            .scalars()
            .all()
        )
    assert prefixes == ["ins_test_acme", "ins_test_revoked"]


async def test_worker_claims_jobs_across_tenants_without_double_claim(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    seed = database.seed
    for tenant, doc in ((seed.tenant_a, seed.doc_a), (seed.tenant_b, seed.doc_b)):
        async with tenant_transaction(app_engine, TenantContext(tenant)) as conn:
            await conn.execute(
                text(
                    "INSERT INTO jobs (tenant_id, kind, payload)"
                    " VALUES (:t, 'ingest_document',"
                    " jsonb_build_object('document_id', CAST(:d AS text)))"
                ),
                {"t": tenant, "d": str(doc)},
            )

    async def claim() -> uuid.UUID | None:
        async with app_engine.begin() as conn:
            row = (
                await conn.execute(text("SELECT tenant_id FROM insera_claim_next_job()"))
            ).first()
            await asyncio.sleep(0.2)  # mantém o lock enquanto o outro worker tenta
            return row.tenant_id if row else None

    claimed = await asyncio.gather(claim(), claim())
    assert set(claimed) == {seed.tenant_a, seed.tenant_b}

    async with app_engine.begin() as conn:
        leftover = (await conn.execute(text("SELECT * FROM insera_claim_next_job()"))).all()
    assert leftover == []


async def test_full_text_ignores_accents_and_vector_search_runs_in_tenant(
    app_engine: AsyncEngine, database: DatabaseUnderTest
) -> None:
    seed = database.seed
    embedding = "[" + ",".join(["0.01"] * 1024) + "]"
    async with tenant_transaction(app_engine, TenantContext(seed.tenant_a)) as conn:
        await conn.execute(
            text(
                "INSERT INTO chunks (tenant_id, document_id, ordinal, content, content_hash,"
                " page_start, page_end, token_count, embedding, embedding_model)"
                " VALUES (:t, :d, 0, 'Cláusula 8. Multa por rescisão antecipada: 20%.',"
                " 'h0', 3, 3, 12, CAST(:e AS halfvec), 'voyage-4')"
            ),
            {"t": seed.tenant_a, "d": seed.doc_a, "e": embedding},
        )
        lexical = (
            (
                await conn.execute(
                    text(
                        "SELECT page_start FROM chunks"
                        " WHERE tsv @@ websearch_to_tsquery('portuguese', unaccent_immutable(:q))"
                    ),
                    {"q": "rescisao clausula"},
                )
            )
            .scalars()
            .all()
        )
        semantic = (
            (
                await conn.execute(
                    text(
                        "SELECT ordinal FROM chunks"
                        " ORDER BY embedding <=> CAST(:e AS halfvec) LIMIT 5"
                    ),
                    {"e": embedding},
                )
            )
            .scalars()
            .all()
        )
    assert lexical == [3]
    assert semantic == [0]

    async with tenant_transaction(app_engine, TenantContext(seed.tenant_b)) as conn:
        other = (await conn.execute(text("SELECT count(*) FROM chunks"))).scalar_one()
    assert other == 0


async def test_verify_app_role_accepts_app_and_rejects_privileged_roles(
    app_engine: AsyncEngine, owner_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    await verify_app_role(app_engine)
    with pytest.raises(UnsafeDatabaseRoleError, match="dono das tabelas"):
        await verify_app_role(owner_engine)
    with pytest.raises(UnsafeDatabaseRoleError):
        await verify_app_role(admin_engine)
