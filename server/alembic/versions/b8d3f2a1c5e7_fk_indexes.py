"""Índices en results.task_id y credits.task_id (acelera borrados, /tasks/next y el balance).

Copiar a server/alembic/versions/. Si ya creaste los índices a mano, no pasa nada (IF NOT EXISTS).
"""
from alembic import op

revision = "b8d3f2a1c5e7"
down_revision = "a7c2e91d4b10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_results_task_id ON results (task_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_credits_task_id ON credits (task_id)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_credits_task_id")
    op.execute("DROP INDEX IF EXISTS ix_results_task_id")
