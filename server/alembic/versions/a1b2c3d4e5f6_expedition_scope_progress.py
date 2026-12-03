"""expedition scope progress (node vs personal)

Revision ID: a1b2c3d4e5f6
Revises: e5b3a9c71d28
Create Date: 2026-12-03 14:30:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a1b2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "e5b3a9c71d28"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "expedition_scope_progress",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("expedition_id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=True),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("current_value", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint(
            "(node_id IS NOT NULL AND user_id IS NULL) OR "
            "(node_id IS NULL AND user_id IS NOT NULL)",
            name="ck_exp_scope_xor",
        ),
        sa.ForeignKeyConstraint(["expedition_id"], ["expeditions.id"]),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_expedition_scope_progress_id", "expedition_scope_progress", ["id"])
    op.create_index(
        "ix_expedition_scope_progress_expedition_id",
        "expedition_scope_progress",
        ["expedition_id"],
    )
    op.create_index(
        "ix_expedition_scope_progress_node_id",
        "expedition_scope_progress",
        ["node_id"],
    )
    op.create_index(
        "ix_expedition_scope_progress_user_id",
        "expedition_scope_progress",
        ["user_id"],
    )
    # Un progreso por (campaña, nodo)
    op.create_index(
        "uq_exp_scope_node",
        "expedition_scope_progress",
        ["expedition_id", "node_id"],
        unique=True,
        postgresql_where=sa.text("node_id IS NOT NULL"),
    )
    # Un progreso por (campaña, usuario personal)
    op.create_index(
        "uq_exp_scope_user",
        "expedition_scope_progress",
        ["expedition_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("user_id IS NOT NULL AND node_id IS NULL"),
    )

    op.create_table(
        "expedition_contributions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("expedition_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=True),
        sa.Column("amount", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["expedition_id"], ["expeditions.id"]),
        sa.ForeignKeyConstraint(["node_id"], ["nodes.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_expedition_contributions_id", "expedition_contributions", ["id"])
    op.create_index(
        "ix_expedition_contributions_expedition_id",
        "expedition_contributions",
        ["expedition_id"],
    )
    op.create_index(
        "ix_expedition_contributions_user_id",
        "expedition_contributions",
        ["user_id"],
    )
    op.create_index(
        "ix_expedition_contributions_node_id",
        "expedition_contributions",
        ["node_id"],
    )
    # Unicidad: (exp, user, node) cuando hay nodo
    op.create_index(
        "uq_exp_contrib_with_node",
        "expedition_contributions",
        ["expedition_id", "user_id", "node_id"],
        unique=True,
        postgresql_where=sa.text("node_id IS NOT NULL"),
    )
    # Unicidad: (exp, user) personal (sin nodo)
    op.create_index(
        "uq_exp_contrib_personal",
        "expedition_contributions",
        ["expedition_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("node_id IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_exp_contrib_personal", table_name="expedition_contributions")
    op.drop_index("uq_exp_contrib_with_node", table_name="expedition_contributions")
    op.drop_index("ix_expedition_contributions_node_id", table_name="expedition_contributions")
    op.drop_index("ix_expedition_contributions_user_id", table_name="expedition_contributions")
    op.drop_index("ix_expedition_contributions_expedition_id", table_name="expedition_contributions")
    op.drop_index("ix_expedition_contributions_id", table_name="expedition_contributions")
    op.drop_table("expedition_contributions")

    op.drop_index("uq_exp_scope_user", table_name="expedition_scope_progress")
    op.drop_index("uq_exp_scope_node", table_name="expedition_scope_progress")
    op.drop_index("ix_expedition_scope_progress_user_id", table_name="expedition_scope_progress")
    op.drop_index("ix_expedition_scope_progress_node_id", table_name="expedition_scope_progress")
    op.drop_index("ix_expedition_scope_progress_expedition_id", table_name="expedition_scope_progress")
    op.drop_index("ix_expedition_scope_progress_id", table_name="expedition_scope_progress")
    op.drop_table("expedition_scope_progress")
