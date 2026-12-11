"""store provider keys as plaintext

Revision ID: c0d8f6a2b741
Revises: d3f8a1c6b905
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c0d8f6a2b741"
down_revision: Union[str, Sequence[str], None] = "d3f8a1c6b905"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("user_provider_credentials")
    }
    if "api_key_encrypted" in columns:
        op.alter_column(
            "user_provider_credentials",
            "api_key_encrypted",
            new_column_name="api_key",
            existing_type=sa.Text(),
            existing_nullable=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("user_provider_credentials")
    }
    if "api_key" in columns:
        op.alter_column(
            "user_provider_credentials",
            "api_key",
            new_column_name="api_key_encrypted",
            existing_type=sa.Text(),
            existing_nullable=False,
        )
