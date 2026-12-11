"""Confirmaciones múltiples: asignaciones, estado de verificación y créditos provisional/consolidado.

Copia este archivo a server/alembic/versions/ y ajusta down_revision con el resultado de:
    docker compose exec api alembic heads
"""
from alembic import op
import sqlalchemy as sa

revision = "a7c2e91d4b10"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # --- tasks ---
    op.add_column("tasks", sa.Column("task_type", sa.String(40), nullable=True))
    op.add_column(
        "tasks",
        sa.Column("required_confirmations", sa.Integer(), nullable=False, server_default="3"),
    )
    op.add_column(
        "tasks",
        sa.Column("verification_status", sa.String(12), nullable=False, server_default="open"),
    )
    op.add_column("tasks", sa.Column("verified_at", sa.DateTime(), nullable=True))
    op.create_index("ix_tasks_task_type", "tasks", ["task_type"])
    op.create_index("ix_tasks_verification_status", "tasks", ["verification_status"])

    # --- results ---
    op.add_column("results", sa.Column("user_id", sa.Integer(), nullable=True))
    op.add_column(
        "results", sa.Column("is_real", sa.Boolean(), nullable=False, server_default="false")
    )
    op.add_column("results", sa.Column("agrees", sa.Boolean(), nullable=True))
    op.create_foreign_key("fk_results_user_id", "results", "users", ["user_id"], ["id"])
    op.create_index("ix_results_user_id", "results", ["user_id"])

    # --- credits ---
    op.add_column(
        "credits",
        sa.Column("state", sa.String(12), nullable=False, server_default="provisional"),
    )
    op.add_column("credits", sa.Column("consolidated_at", sa.DateTime(), nullable=True))
    op.create_index("ix_credits_state", "credits", ["state"])

    # --- task_assignments ---
    op.create_table(
        "task_assignments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), sa.ForeignKey("tasks.id"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("assigned_at", sa.DateTime(), nullable=False),
        sa.Column("submitted_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("task_id", "user_id", name="uq_task_assignment_task_user"),
    )
    op.create_index("ix_task_assignments_id", "task_assignments", ["id"])
    op.create_index("ix_task_assignments_task_id", "task_assignments", ["task_id"])
    op.create_index("ix_task_assignments_user_id", "task_assignments", ["user_id"])

    # --- backfill (los datos antiguos quedan clasificados; la limpieza va en el SQL aparte) ---
    op.execute("UPDATE tasks SET task_type = lower(payload::json->>'type') WHERE task_type IS NULL")
    op.execute(
        "UPDATE results r SET user_id = t.user_id FROM tasks t "
        "WHERE t.id = r.task_id AND r.user_id IS NULL"
    )
    op.execute(
        """
        UPDATE results r SET is_real = TRUE
        FROM tasks t
        WHERE t.id = r.task_id
          AND t.task_type = 'biodiversity'
          AND (r.output::json->>'method') IS NOT NULL
          AND (r.output::json->>'method') NOT IN ('placeholder', 'placeholder_fallback')
          AND coalesce((r.output::json->>'simulated')::boolean, FALSE) = FALSE
        """
    )


def downgrade() -> None:
    op.drop_table("task_assignments")
    op.drop_index("ix_credits_state", table_name="credits")
    op.drop_column("credits", "consolidated_at")
    op.drop_column("credits", "state")
    op.drop_index("ix_results_user_id", table_name="results")
    op.drop_constraint("fk_results_user_id", "results", type_="foreignkey")
    op.drop_column("results", "agrees")
    op.drop_column("results", "is_real")
    op.drop_column("results", "user_id")
    op.drop_index("ix_tasks_verification_status", table_name="tasks")
    op.drop_index("ix_tasks_task_type", table_name="tasks")
    op.drop_column("tasks", "verified_at")
    op.drop_column("tasks", "verification_status")
    op.drop_column("tasks", "required_confirmations")
    op.drop_column("tasks", "task_type")
