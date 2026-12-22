"""M3: estado, versão do prompt e chave usada em query_logs.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-22
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UPGRADE_SQL = """
ALTER TABLE query_logs
  ADD COLUMN status text NOT NULL DEFAULT 'answered',
  ADD COLUMN prompt_version text,
  ADD COLUMN api_key_id uuid,
  ADD COLUMN queries text[];
CREATE INDEX query_logs_tenant_created ON query_logs (tenant_id, created_at DESC);
"""

DOWNGRADE_SQL = """
DROP INDEX query_logs_tenant_created;
ALTER TABLE query_logs
  DROP COLUMN status, DROP COLUMN prompt_version, DROP COLUMN api_key_id, DROP COLUMN queries;
"""


def upgrade() -> None:
    op.execute(UPGRADE_SQL)


def downgrade() -> None:
    op.execute(DOWNGRADE_SQL)
