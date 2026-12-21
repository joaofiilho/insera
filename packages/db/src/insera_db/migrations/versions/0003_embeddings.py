"""M2: job ``embed_document`` e contexto do documento no índice lexical.

A coluna gerada ``tsv`` passa a incluir ``context`` (abertura do documento).
Recriá-la reescreve a tabela ``chunks``: barato agora, janela de manutenção
quando houver volume.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-21
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
ALTER TABLE chunks ADD COLUMN context text NOT NULL DEFAULT '';
UPDATE chunks c SET context = d.context
  FROM (SELECT tenant_id, document_id,
               left(string_agg(regexp_replace(content, '\\s+', ' ', 'g'), ' '
                                ORDER BY ordinal), 500) AS context
          FROM chunks WHERE ordinal < 5 GROUP BY tenant_id, document_id) d
 WHERE c.tenant_id = d.tenant_id AND c.document_id = d.document_id;
ALTER TABLE chunks DROP COLUMN tsv;
ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS
  (to_tsvector('portuguese', unaccent_immutable(context || ' ' || content))) STORED;
CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv);
ALTER TABLE jobs DROP CONSTRAINT jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
  CHECK (kind IN ('ingest_document', 'delete_document', 'embed_document'));
"""

DOWNGRADE_SQL = """
ALTER TABLE chunks DROP COLUMN tsv;
ALTER TABLE chunks ADD COLUMN tsv tsvector GENERATED ALWAYS AS
  (to_tsvector('portuguese', unaccent_immutable(content))) STORED;
CREATE INDEX chunks_tsv_gin ON chunks USING gin (tsv);
ALTER TABLE chunks DROP COLUMN context;
DELETE FROM jobs WHERE kind = 'embed_document';
ALTER TABLE jobs DROP CONSTRAINT jobs_kind_check;
ALTER TABLE jobs ADD CONSTRAINT jobs_kind_check
  CHECK (kind IN ('ingest_document', 'delete_document'));
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
