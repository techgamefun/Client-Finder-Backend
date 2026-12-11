"""add website notes

Revision ID: f8c3a5d2e791
Revises: d4e8f1a7b902
Create Date: 2026-12-12 00:43:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f8c3a5d2e791"
down_revision: Union[str, Sequence[str], None] = "d4e8f1a7b902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "websites",
        sa.Column("notes", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("websites", "notes")
