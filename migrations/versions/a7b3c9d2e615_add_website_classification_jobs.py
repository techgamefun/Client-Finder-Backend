"""Add durable saved-website classification jobs.

Revision ID: a7b3c9d2e615
Revises: ce4b8a1d7f30
"""

from alembic import op
import sqlalchemy as sa


revision = "a7b3c9d2e615"
down_revision = "ce4b8a1d7f30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "website_classification_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("website_id", sa.Uuid(), nullable=False),
        sa.Column("source_crawl_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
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
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_website_classification_jobs_status_allowed",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_crawl_id"],
            ["website_crawls.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_website_classification_jobs_organization_id",
        "website_classification_jobs",
        ["organization_id"],
    )
    op.create_index(
        "ix_website_classification_jobs_created_by_user_id",
        "website_classification_jobs",
        ["created_by_user_id"],
    )
    op.create_index(
        "ix_website_classification_jobs_status_created_at",
        "website_classification_jobs",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_website_classification_jobs_organization_created_at",
        "website_classification_jobs",
        ["organization_id", "created_at"],
    )
    op.create_index(
        "ix_website_classification_jobs_website_created_at",
        "website_classification_jobs",
        ["website_id", "created_at"],
    )
    op.create_index(
        "uq_website_classification_jobs_active_source",
        "website_classification_jobs",
        ["website_id", "source_crawl_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
        sqlite_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_website_classification_jobs_active_source",
        table_name="website_classification_jobs",
    )
    op.drop_table("website_classification_jobs")
