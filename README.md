# Insera

Document Intelligence com RAG, multi-tenant desde o primeiro schema.

Plano da Fase 1 (MVP): contratos B2B em PDF, busca híbrida (pgvector + full-text
em português) e respostas com citação de página.

## Estrutura

```
apps/        api (FastAPI), worker (ingestão), web (Next.js)
packages/    core (domínio), db (sessões com tenant, fila, migrações),
             storage (R2/S3 com escopo de tenant), ingestion (parser e chunker),
             embeddings (adaptador Voyage), retrieval (busca híbrida),
             testing (fixtures de teste, só desenvolvimento)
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

Para o teste de OCR, instale o Tesseract com português (`apt install
tesseract-ocr tesseract-ocr-por` ou `brew install tesseract tesseract-lang`).
Sem ele, o teste é pulado localmente; no CI ele é obrigatório.

## Ingestão

```bash
# tenant e API key (conecta como dono do schema)
uv run insera-admin create-tenant acme "Acme Indústria"
uv run insera-admin create-api-key acme          # imprime ins_xxx.yyy uma única vez

uv run uvicorn insera_api.app:build_production_app --factory --port 8000
uv run insera-worker

curl -H "Authorization: Bearer $KEY" -F file=@contrato.pdf localhost:8000/v1/documents
curl -H "Authorization: Bearer $KEY" localhost:8000/v1/documents/<id>
```

Fluxo: o upload calcula o SHA-256, grava em
`tenants/{tenant_id}/documents/{document_id}/{sha256}` e, na mesma transação,
registra o documento e enfileira o job (reenviar o mesmo arquivo devolve o
documento existente). O worker reserva o job com `FOR UPDATE SKIP LOCKED`,
extrai texto e tabelas (OCR só em páginas sem texto), divide por cláusula e
grava os chunks com página de origem. Falha transitória: até 3 tentativas com
backoff exponencial (30 s, 60 s). Decisões em
[ADR 0002](docs/adr/0002-fila-postgres.md) e [ADR 0003](docs/adr/0003-parser-pdf.md).

## Busca híbrida

O worker gera um embedding por chunk (Voyage, `INSERA_VOYAGE_API_KEY`) e a busca
funde vetorial (HNSW) e lexical (BM25) por RRF, sob o mesmo RLS. Para indexar sem
chave, `INSERA_EMBEDDINGS_ENABLED=false`; depois, para preencher o que falta:

```bash
uv run insera-admin backfill-embeddings   # enfileira; o worker processa
```

Decisões em [ADR 0004](docs/adr/0004-retrieval-hibrido.md); medição em
[eval/README.md](eval/README.md). Requer pgvector ≥ 0.8.

## Isolamento entre tenants

A aplicação nunca acessa dados sem um `TenantContext`:

```python
async with tenant_transaction(engine, TenantContext(tenant_id)) as conn:
    ...
```

O Postgres aplica RLS em toda tabela de cliente, e uma query sem tenant definido
falha. Detalhes e motivos em
[docs/adr/0001-multitenancy-rls.md](docs/adr/0001-multitenancy-rls.md).
