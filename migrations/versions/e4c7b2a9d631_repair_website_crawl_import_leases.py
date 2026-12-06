"""repair missing lease columns on website crawl imports

Revision ID: e4c7b2a9d631
Revises: f7e2a6c4b8d1
Create Date: 2026-12-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e4c7b2a9d631"
down_revision: Union[str, Sequence[str], None] = "f7e2a6c4b8d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE_NAME = "website_crawl_batch_imports"
_LEASE_INDEX_NAME = "ix_website_crawl_batch_imports_status_lease_expires_at"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE_NAME):
        raise RuntimeError(
            f"Expected table {_TABLE_NAME!r} before applying lease repair."
        )

    columns = {
        column["name"]
        for column in inspector.get_columns(_TABLE_NAME)
    }
    if "lease_token" not in columns:
        op.add_column(
            _TABLE_NAME,
            sa.Column("lease_token", sa.Uuid(), nullable=True),
        )
    if "lease_expires_at" not in columns:
        op.add_column(
            _TABLE_NAME,
            sa.Column(
                "lease_expires_at",
                sa.DateTime(timezone=True),
                nullable=True,
            ),
        )

    indexes = {
        index["name"]
        for index in sa.inspect(op.get_bind()).get_indexes(_TABLE_NAME)
    }
    if _LEASE_INDEX_NAME not in indexes:
        op.create_index(
            _LEASE_INDEX_NAME,
            _TABLE_NAME,
            ["status", "lease_expires_at"],
        )


def downgrade() -> None:
    # These columns are part of the intended schema from revision d9e2f6a1c4b8.
    pass
