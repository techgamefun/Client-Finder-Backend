"""stage website crawl import URLs and independently lease chunks

Revision ID: f19c2e8a4b70
Revises: e4c7b2a9d631
Create Date: 2026-12-07
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f19c2e8a4b70"
down_revision: Union[str, Sequence[str], None] = "e4c7b2a9d631"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_IMPORTS_TABLE = "website_crawl_batch_imports"
_URLS_TABLE = "website_crawl_batch_import_urls"
_CHUNKS_TABLE = "website_crawl_batch_import_chunks"


def upgrade() -> None:
    op.create_table(
        _URLS_TABLE,
        sa.Column("import_id", sa.Uuid(), nullable=False),
        sa.Column("url_index", sa.Integer(), nullable=False),
        sa.Column("website_url", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_id"],
            [f"{_IMPORTS_TABLE}.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("import_id", "url_index"),
    )
    op.create_table(
        _CHUNKS_TABLE,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("import_id", sa.Uuid(), nullable=False),
        sa.Column("start_url_index", sa.Integer(), nullable=False),
        sa.Column("end_url_index", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="queued",
            nullable=False,
        ),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["import_id"],
            [f"{_IMPORTS_TABLE}.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "import_id",
            "start_url_index",
            name="uq_website_crawl_batch_import_chunks_import_start",
        ),
    )
    op.create_index(
        "ix_website_crawl_batch_import_chunks_status_lease",
        _CHUNKS_TABLE,
        ["status", "lease_expires_at"],
    )
    op.create_index(
        "ix_website_crawl_batch_import_chunks_import_start",
        _CHUNKS_TABLE,
        ["import_id", "start_url_index"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    imports = sa.table(
        _IMPORTS_TABLE,
        sa.column("id", sa.Uuid()),
        sa.column("status", sa.String()),
        sa.column("website_urls", sa.JSON()),
        sa.column("total_urls", sa.Integer()),
        sa.column("unique_url_count", sa.Integer()),
        sa.column("processed_url_count", sa.Integer()),
        sa.column("queued_count", sa.Integer()),
        sa.column("excluded_count", sa.Integer()),
        sa.column("duplicate_count", sa.Integer()),
        sa.column("next_url_index", sa.Integer()),
        sa.column("lease_token", sa.Uuid()),
        sa.column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.column("completed_at", sa.DateTime(timezone=True)),
        sa.column("error", sa.Text()),
    )
    urls = sa.table(
        _URLS_TABLE,
        sa.column("import_id", sa.Uuid()),
        sa.column("url_index", sa.Integer()),
        sa.column("website_url", sa.Text()),
    )
    chunks = sa.table(
        _CHUNKS_TABLE,
        sa.column("import_id", sa.Uuid()),
        sa.column("start_url_index", sa.Integer()),
        sa.column("end_url_index", sa.Integer()),
        sa.column("status", sa.String()),
    )

    active_imports = bind.execute(
        sa.select(imports.c.id, imports.c.duplicate_count).where(
            imports.c.status.in_(["queued", "processing"]),
            sa.exists(
                sa.select(urls.c.import_id).where(
                    urls.c.import_id == imports.c.id,
                )
            ),
        )
    ).all()
    for import_id, duplicate_count in active_imports:
        pending_urls = bind.execute(
            sa.select(urls.c.website_url)
            .select_from(
                urls.join(
                    chunks,
                    sa.and_(
                        chunks.c.import_id == urls.c.import_id,
                        urls.c.url_index >= chunks.c.start_url_index,
                        urls.c.url_index < chunks.c.end_url_index,
                    ),
                )
            )
            .where(
                urls.c.import_id == import_id,
                chunks.c.status != "completed",
            )
            .order_by(urls.c.url_index)
        ).scalars().all()
        bind.execute(
            imports.update()
            .where(imports.c.id == import_id)
            .values(
                website_urls=pending_urls,
                status="queued",
                total_urls=len(pending_urls) + int(duplicate_count),
                unique_url_count=len(pending_urls),
                processed_url_count=0,
                queued_count=0,
                excluded_count=0,
                next_url_index=0,
                lease_token=None,
                lease_expires_at=None,
                completed_at=None,
                error=None,
            )
        )

    op.drop_index(
        "ix_website_crawl_batch_import_chunks_import_start",
        table_name=_CHUNKS_TABLE,
    )
    op.drop_index(
        "ix_website_crawl_batch_import_chunks_status_lease",
        table_name=_CHUNKS_TABLE,
    )
    op.drop_table(_CHUNKS_TABLE)
    op.drop_table(_URLS_TABLE)
