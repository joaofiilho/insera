# Insera

Document Intelligence com RAG, multi-tenant desde o primeiro schema.

Plano da Fase 1 (MVP): contratos B2B em PDF, busca híbrida (pgvector + full-text
em português) e respostas com citação de página.

## Estrutura

```
apps/        api (FastAPI), worker (ingestão), web (Next.js)
packages/    core (domínio), db (sessões com tenant, migrações), ...
eval/        golden set e harness de avaliação
infra/       compose local, Postgres, deploy
docs/adr/    decisões de arquitetura
```

## Rodando localmente

Requisitos: [uv](https://docs.astral.sh/uv/) e Docker.

```bash
docker compose -f infra/compose.yaml up -d
cp .env.example .env && set -a && . ./.env && set +a
uv sync
uv run alembic -c packages/db/alembic.ini upgrade head
uv run pytest
```

## Isolamento entre tenants

A aplicação nunca acessa dados sem um `TenantContext`:

```python
async with tenant_transaction(engine, TenantContext(tenant_id)) as conn:
    ...
```

O Postgres aplica RLS em toda tabela de cliente, e uma query sem tenant definido
falha. Detalhes e motivos em
[docs/adr/0001-multitenancy-rls.md](docs/adr/0001-multitenancy-rls.md).
