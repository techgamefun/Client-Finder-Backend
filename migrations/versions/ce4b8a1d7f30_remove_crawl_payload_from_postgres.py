"""remove crawl payload columns after B2 backfill

Revision ID: ce4b8a1d7f30
Revises: ca31d8f6b204
Create Date: 2026-11-30 20:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "ce4b8a1d7f30"
down_revision: Union[str, Sequence[str], None] = "ca31d8f6b204"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_CRAWL_PAYLOAD_COLUMNS = (
    "site_type",
    "home_page_url",
    "home_content",
    "about_page_url",
    "about_content",
    "blog_page_url",
    "blog_content",
    "service_page_url",
    "service_content",
    "contact_page_url",
    "contact_content",
    "goals_page_url",
    "goals_content",
    "classification_signals",
    "social_links",
)


def upgrade() -> None:
    connection = op.get_bind()
    incomplete = connection.execute(
        sa.text(
            "SELECT count(*) FROM website_crawls "
            "WHERE page_data_schema_version IS DISTINCT FROM 3 "
            "OR page_data_object_key IS NULL"
        )
    ).scalar_one()
    if incomplete:
        raise RuntimeError(
            "Crawl data must be backfilled to B2 before removing PostgreSQL "
            "payload columns. Run the website crawler worker with "
            "--backfill-crawl-pages, then retry this migration."
        )

    for column in _CRAWL_PAYLOAD_COLUMNS:
        op.drop_column("website_crawls", column)


def downgrade() -> None:
    op.add_column(
        "website_crawls",
        sa.Column("site_type", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "website_crawls",
        sa.Column("home_page_url", sa.String(length=2000), nullable=True),
    )
    for page in ("home", "about", "blog", "service", "contact", "goals"):
        if page != "home":
            op.add_column(
                "website_crawls",
                sa.Column(
                    f"{page}_page_url",
                    sa.String(length=2000),
                    nullable=True,
                ),
            )
        op.add_column(
            "website_crawls",
            sa.Column(f"{page}_content", sa.Text(), nullable=True),
        )
    op.add_column(
        "website_crawls",
        sa.Column(
            "classification_signals",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )
    op.add_column(
        "website_crawls",
        sa.Column(
            "social_links",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )
