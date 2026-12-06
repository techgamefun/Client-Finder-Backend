"""create durable website crawl batch imports

Revision ID: d9e2f6a1c4b8
Revises: c8d4a19f6b20
Create Date: 2026-12-05 11:10:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9e2f6a1c4b8"
down_revision: Union[str, Sequence[str], None] = "c8d4a19f6b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "website_crawl_batch_imports",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("website_urls", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("total_urls", sa.Integer(), nullable=False),
        sa.Column("unique_url_count", sa.Integer(), nullable=False),
        sa.Column(
            "processed_url_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "duplicate_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "queued_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "excluded_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "next_url_index",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "excluded_details",
            sa.JSON(),
            server_default=sa.text("'[]'"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("group_id", sa.Uuid(), nullable=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            nullable=False,
        ),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["website_groups.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_website_crawl_batch_imports_status",
        "website_crawl_batch_imports",
        ["status"],
    )
    op.create_index(
        "ix_website_crawl_batch_imports_group_id",
        "website_crawl_batch_imports",
        ["group_id"],
    )
    op.create_index(
        "ix_website_crawl_batch_imports_organization_id",
        "website_crawl_batch_imports",
        ["organization_id"],
    )
    op.create_index(
        "ix_website_crawl_batch_imports_created_by_user_id",
        "website_crawl_batch_imports",
        ["created_by_user_id"],
    )
    op.create_index(
        "ix_website_crawl_batch_imports_organization_created_at",
        "website_crawl_batch_imports",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_website_crawl_batch_imports_status_lease_expires_at",
        "website_crawl_batch_imports",
        ["status", "lease_expires_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_website_crawl_batch_imports_status_lease_expires_at",
        table_name="website_crawl_batch_imports",
    )
    op.drop_index(
        "ix_website_crawl_batch_imports_organization_created_at",
        table_name="website_crawl_batch_imports",
    )
    op.drop_index(
        "ix_website_crawl_batch_imports_created_by_user_id",
        table_name="website_crawl_batch_imports",
    )
    op.drop_index(
        "ix_website_crawl_batch_imports_organization_id",
        table_name="website_crawl_batch_imports",
    )
    op.drop_index(
        "ix_website_crawl_batch_imports_group_id",
        table_name="website_crawl_batch_imports",
    )
    op.drop_index(
        "ix_website_crawl_batch_imports_status",
        table_name="website_crawl_batch_imports",
    )
    op.drop_table("website_crawl_batch_imports")
