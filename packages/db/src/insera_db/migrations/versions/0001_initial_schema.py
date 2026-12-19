"""Schema inicial multi-tenant com Row-Level Security.

Isolamento em três camadas:
1. a aplicação sempre abre transação com ``app.tenant_id`` definido;
2. RLS em toda tabela de tenant, com política só para ``insera_app``: sem tenant
   definido, a query falha; qualquer outro papel (exceto o dono) não vê nada;
3. chaves estrangeiras compostas ``(tenant_id, id)`` impedem referência cruzada.

O papel ``insera_app`` (NOLOGIN) recebe os privilégios. Cada ambiente cria seu
usuário de login como membro dele (ver docs/adr/0001-multitenancy-rls.md). Esse
usuário não pode ser dono das tabelas nem superusuário, porque ambos ignoram RLS.

Revision ID: 0001
Revises:
Create Date: 2026-12-19
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TENANT_TABLES = ("api_keys", "documents", "chunks", "jobs", "query_logs")

UPGRADE_SQL = r"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS unaccent;

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'insera_app') THEN
    CREATE ROLE insera_app NOLOGIN;
  END IF;
END
$$;

-- unaccent() é STABLE; coluna gerada exige função IMMUTABLE.
CREATE FUNCTION unaccent_immutable(text) RETURNS text
  LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
  AS $$ SELECT public.unaccent('public.unaccent'::regdictionary, $1) $$;

-- Tenant da transação corrente. Falha fechada: sem tenant definido, erro.
CREATE FUNCTION insera_current_tenant() RETURNS uuid
  LANGUAGE plpgsql STABLE
  AS $$
DECLARE
  v text := current_setting('app.tenant_id', true);
BEGIN
  IF v IS NULL OR v = '' THEN
    RAISE EXCEPTION 'app.tenant_id não definido nesta transação'
      USING ERRCODE = 'insufficient_privilege';
  END IF;
  RETURN v::uuid;
END
$$;

CREATE TABLE tenants (
  id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug        text NOT NULL UNIQUE,
  name        text NOT NULL,
  settings    jsonb NOT NULL DEFAULT '{}',
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE api_keys (
  id          uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  prefix      text NOT NULL UNIQUE,
  key_hash    text NOT NULL,
  scopes      text[] NOT NULL DEFAULT '{query,ingest}',
  revoked_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id)
);

CREATE TABLE documents (
  id           uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id    uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  filename     text NOT NULL,
  mime_type    text NOT NULL,
  sha256       text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
  storage_key  text NOT NULL,
  page_count   int,
  status       text NOT NULL DEFAULT 'pending'
               CHECK (status IN ('pending', 'processing', 'indexed', 'failed', 'deleting')),
  error        text,
  metadata     jsonb NOT NULL DEFAULT '{}',
  created_at   timestamptz NOT NULL DEFAULT now(),
  indexed_at   timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, sha256)
);

CREATE TABLE chunks (
  id               uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL,
  document_id      uuid NOT NULL,
  ordinal          int NOT NULL,
  content          text NOT NULL,
  content_hash     text NOT NULL,
  page_start       int NOT NULL,
  page_end         int NOT NULL CHECK (page_end >= page_start),
  section_path     text[],
  chunk_type       text NOT NULL DEFAULT 'text' CHECK (chunk_type IN ('text', 'table', 'header')),
  token_count      int NOT NULL,
  embedding        halfvec(1024),
  embedding_model  text,
  tsv              tsvector GENERATED ALWAYS AS
                   (to_tsvector('portuguese', unaccent_immutable(content))) STORED,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, document_id, ordinal),
  FOREIGN KEY (tenant_id, document_id)
    REFERENCES documents (tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX chunks_embedding_hnsw ON chunks
  USING hnsw (embedding halfvec_cosine_ops) WITH (m = 16, ef_construction = 64);
CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv);

CREATE TABLE jobs (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  kind        text NOT NULL CHECK (kind IN ('ingest_document', 'delete_document')),
  payload     jsonb NOT NULL,
  status      text NOT NULL DEFAULT 'queued'
              CHECK (status IN ('queued', 'running', 'done', 'failed')),
  attempts    int NOT NULL DEFAULT 0,
  run_after   timestamptz NOT NULL DEFAULT now(),
  locked_at   timestamptz,
  last_error  text,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_ready ON jobs (run_after) WHERE status = 'queued';

CREATE TABLE query_logs (
  id               uuid NOT NULL DEFAULT gen_random_uuid(),
  tenant_id        uuid NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
  question         text NOT NULL,
  answer           text,
  cited_chunk_ids  uuid[],
  retrieved        jsonb,
  latency_ms       jsonb,
  input_tokens     int,
  output_tokens    int,
  cached_tokens    int,
  cost_usd         numeric(10, 6),
  model            text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, id)
);

-- RLS ------------------------------------------------------------------------
-- Sem FORCE de propósito: o dono precisa ler sem tenant dentro das funções
-- SECURITY DEFINER abaixo. A proteção contra conectar a aplicação como dono é
-- insera_db.verify_app_role(), chamada na inicialização da API e do worker.
-- Políticas valem só para insera_app; outros papéis caem no default deny do RLS.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenants TO insera_app
  USING (id = (SELECT insera_current_tenant()));
"""

POLICY_SQL = """
ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {t} TO insera_app
  USING      (tenant_id = (SELECT insera_current_tenant()))
  WITH CHECK (tenant_id = (SELECT insera_current_tenant()));
GRANT SELECT, INSERT, UPDATE, DELETE ON {t} TO insera_app;
"""

FUNCTIONS_AND_GRANTS_SQL = r"""
-- Operações que precisam acontecer antes de o tenant ser conhecido rodam em
-- funções SECURITY DEFINER estreitas, nunca com BYPASSRLS no papel da aplicação.

-- Autenticação: resolve o tenant a partir do prefixo público da API key.
-- A verificação do hash (argon2id) acontece na aplicação.
CREATE FUNCTION insera_resolve_api_key(p_prefix text)
  RETURNS TABLE (api_key_id uuid, tenant_id uuid, key_hash text, scopes text[])
  LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp
  AS $$
    SELECT k.id, k.tenant_id, k.key_hash, k.scopes
      FROM api_keys k
     WHERE k.prefix = p_prefix AND k.revoked_at IS NULL
  $$;

-- Worker: reserva o próximo job pronto, de qualquer tenant. O worker então abre
-- transação com o tenant_id do job para todo o processamento.
CREATE FUNCTION insera_claim_next_job()
  RETURNS TABLE (job_id bigint, tenant_id uuid, kind text, payload jsonb, attempts int)
  LANGUAGE sql VOLATILE SECURITY DEFINER
  SET search_path = public, pg_temp
  AS $$
    UPDATE jobs j
       SET status = 'running', locked_at = now(), attempts = j.attempts + 1
     WHERE j.id = (
             SELECT id FROM jobs
              WHERE status = 'queued' AND run_after <= now()
              ORDER BY run_after, id
              FOR UPDATE SKIP LOCKED
              LIMIT 1
           )
    RETURNING j.id, j.tenant_id, j.kind, j.payload, j.attempts
  $$;

REVOKE ALL ON FUNCTION insera_resolve_api_key(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION insera_claim_next_job() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION insera_resolve_api_key(text) TO insera_app;
GRANT EXECUTE ON FUNCTION insera_claim_next_job() TO insera_app;
GRANT EXECUTE ON FUNCTION insera_current_tenant() TO insera_app;
GRANT EXECUTE ON FUNCTION unaccent_immutable(text) TO insera_app;

GRANT USAGE ON SCHEMA public TO insera_app;
GRANT SELECT ON tenants TO insera_app;
"""

DOWNGRADE_SQL = """
DROP FUNCTION IF EXISTS insera_claim_next_job();
DROP FUNCTION IF EXISTS insera_resolve_api_key(text);
DROP TABLE IF EXISTS query_logs, jobs, chunks, documents, api_keys, tenants;
DROP FUNCTION IF EXISTS insera_current_tenant();
DROP FUNCTION IF EXISTS unaccent_immutable(text);
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)
    for table in TENANT_TABLES:
        op.execute(POLICY_SQL.format(t=table))
    op.execute(FUNCTIONS_AND_GRANTS_SQL)


def downgrade() -> None:
    # O papel insera_app é global ao cluster e pode ter membros; não é removido aqui.
    op.execute(DOWNGRADE_SQL)
