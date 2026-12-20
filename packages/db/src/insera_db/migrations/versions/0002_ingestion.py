"""Ingestão: tamanho do arquivo e recuperação de jobs órfãos.

``insera_requeue_stale_jobs`` devolve à fila jobs em ``running`` cujo worker
morreu (lease expirado). Como ``insera_claim_next_job``, precisa enxergar jobs de
todos os tenants, então é SECURITY DEFINER, com ``search_path`` fixo e sem
parâmetros que permitam escolher tenant ou linhas arbitrárias.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-19
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE_SQL = r"""
ALTER TABLE documents ADD COLUMN size_bytes bigint CHECK (size_bytes >= 0);

CREATE INDEX jobs_running_locked ON jobs (locked_at) WHERE status = 'running';

CREATE FUNCTION insera_requeue_stale_jobs(p_lease interval, p_max_attempts int)
  RETURNS int
  LANGUAGE plpgsql VOLATILE SECURITY DEFINER
  SET search_path = public, pg_temp
  AS $$
DECLARE
  n int;
BEGIN
  IF p_lease < interval '1 minute' THEN
    RAISE EXCEPTION 'lease mínimo é 1 minuto';
  END IF;
  WITH stale AS (
    SELECT id FROM jobs
     WHERE status = 'running' AND locked_at < now() - p_lease
     FOR UPDATE SKIP LOCKED
  ), moved AS (
    UPDATE jobs j
       SET status = CASE WHEN j.attempts >= p_max_attempts THEN 'failed' ELSE 'queued' END,
           locked_at = NULL,
           run_after = now(),
           last_error = concat_ws(E'\n', j.last_error, 'lease expirado (worker interrompido)')
      FROM stale
     WHERE j.id = stale.id
    RETURNING j.tenant_id, j.kind, j.payload, j.status
  ), docs AS (
    -- O documento acompanha o job: volta a pending ou falha com erro legível.
    UPDATE documents d
       SET status = CASE WHEN m.status = 'failed' THEN 'failed' ELSE 'pending' END,
           error = CASE WHEN m.status = 'failed'
                        THEN 'processamento interrompido repetidamente; reenvie o arquivo'
                        ELSE d.error END
      FROM moved m
     WHERE m.kind = 'ingest_document'
       AND d.tenant_id = m.tenant_id
       AND d.id::text = m.payload->>'document_id'
       AND d.status = 'processing'
    RETURNING d.id
  )
  SELECT count(*) INTO n FROM moved;
  RETURN n;
END
$$;

REVOKE ALL ON FUNCTION insera_requeue_stale_jobs(interval, int) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION insera_requeue_stale_jobs(interval, int) TO insera_app;
"""

DOWNGRADE_SQL = """
DROP FUNCTION IF EXISTS insera_requeue_stale_jobs(interval, int);
DROP INDEX IF EXISTS jobs_running_locked;
ALTER TABLE documents DROP COLUMN IF EXISTS size_bytes;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
