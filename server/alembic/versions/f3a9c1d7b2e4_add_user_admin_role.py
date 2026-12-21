"""add users.admin_role (rol en el panel /admin)

Revision ID: f3a9c1d7b2e4
Revises: b8d3f2a1c5e7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a9c1d7b2e4"
down_revision: Union[str, Sequence[str], None] = "b8d3f2a1c5e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("admin_role", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "admin_role")
