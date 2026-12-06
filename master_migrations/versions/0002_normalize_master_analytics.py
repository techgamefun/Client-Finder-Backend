"""normalize shared website analytics into relational tables

Revision ID: 0002_normalize_master_analytics
Revises: 0001_master_websites
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0002_normalize_master_analytics"
down_revision: Union[str, Sequence[str], None] = "0001_master_websites"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("master_websites", sa.Column("category", sa.String(64)))
    op.add_column("master_websites", sa.Column("page_type", sa.String(64)))
    op.add_column(
        "master_websites",
        sa.Column(
            "site_topic",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("master_websites", sa.Column("language", sa.String(35)))
    op.add_column("master_websites", sa.Column("favicon_url", sa.String(2000)))
    op.add_column(
        "master_websites",
        sa.Column("ahrefs_domain_rating", sa.Float()),
    )
    op.add_column(
        "master_websites",
        sa.Column(
            "ahrefs_domain_rating_license_url",
            sa.String(2048),
        ),
    )
    op.add_column(
        "master_websites",
        sa.Column(
            "ahrefs_domain_rating_fetched_at",
            sa.DateTime(timezone=True),
        ),
    )
    op.create_table(
        "master_website_crawls",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("website_url", sa.String(2000), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("page_data_object_key", sa.String(1024)),
        sa.Column("page_data_schema_version", sa.Integer()),
        sa.Column("crawled_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_master_website_crawls_master_website_id",
        "master_website_crawls",
        ["master_website_id"],
    )
    op.create_index(
        "ix_master_website_crawls_latest",
        "master_website_crawls",
        ["master_website_id", "crawled_at"],
    )
    op.create_table(
        "master_pagespeed_scans",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("website_url", sa.String(2000), nullable=False),
        sa.Column("strategy", sa.String(10), nullable=False),
        sa.Column("performance", sa.Integer()),
        sa.Column("accessibility", sa.Integer()),
        sa.Column("best_practices", sa.Integer()),
        sa.Column("seo", sa.Integer()),
        sa.Column("scanned_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_master_pagespeed_scans_master_website_id",
        "master_pagespeed_scans",
        ["master_website_id"],
    )
    op.create_index(
        "ix_master_pagespeed_latest",
        "master_pagespeed_scans",
        ["master_website_id", "strategy", "scanned_at"],
    )
    op.create_table(
        "master_hypestat_profiles",
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("monthly_visits", sa.Integer()),
        sa.Column("referring_domains", sa.Integer()),
        sa.Column("global_rank", sa.Integer()),
        sa.Column("country", sa.String(100)),
        sa.Column("backlink_countries", postgresql.JSONB()),
        sa.Column("audience_countries", postgresql.JSONB()),
        sa.Column("raw_payload", postgresql.JSONB()),
        sa.Column("error", sa.Text()),
        sa.Column("checked_at", sa.DateTime(timezone=True)),
        sa.Column("fetched_at", sa.DateTime(timezone=True)),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("master_website_id"),
    )
    op.create_table(
        "master_ahrefs_metrics",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("domain_rating", sa.Float(), nullable=False),
        sa.Column("license_url", sa.String(2048), nullable=False),
        sa.Column("organic_traffic", sa.Integer()),
        sa.Column("organic_traffic_cost_cents", sa.Integer()),
        sa.Column("organic_keywords", sa.Integer()),
        sa.Column("backlinks_live", sa.Integer()),
        sa.Column("backlinks_all_time", sa.Integer()),
        sa.Column("refdomains_live", sa.Integer()),
        sa.Column("refdomains_all_time", sa.Integer()),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "master_website_id",
            "snapshot_date",
            name="uq_master_ahrefs_metrics_website_date",
        ),
    )
    op.create_index(
        "ix_master_ahrefs_metrics_master_website_id",
        "master_ahrefs_metrics",
        ["master_website_id"],
    )
    op.create_index(
        "ix_master_ahrefs_metrics_latest",
        "master_ahrefs_metrics",
        ["master_website_id", "fetched_at"],
    )
    op.create_table(
        "master_corpus_analyses",
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("algorithm_version", sa.Integer(), nullable=False),
        sa.Column("source_crawled_at", sa.DateTime(timezone=True)),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("master_website_id"),
    )
    op.create_table(
        "master_corpus_words",
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("word", sa.String(255), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("is_phrase", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_corpus_analyses.master_website_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("master_website_id", "word"),
    )
    op.create_table(
        "master_website_services",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("service_type", sa.String(100), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("amount", sa.Float()),
        sa.Column("currency_code", sa.String(3)),
        sa.Column("price_basis", sa.String(20)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["master_website_id"],
            ["master_websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_master_website_services_master_website_id",
        "master_website_services",
        ["master_website_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_master_website_services_master_website_id",
        table_name="master_website_services",
    )
    op.drop_table("master_website_services")
    op.drop_table("master_corpus_words")
    op.drop_table("master_corpus_analyses")
    op.drop_index(
        "ix_master_ahrefs_metrics_latest",
        table_name="master_ahrefs_metrics",
    )
    op.drop_index(
        "ix_master_ahrefs_metrics_master_website_id",
        table_name="master_ahrefs_metrics",
    )
    op.drop_table("master_ahrefs_metrics")
    op.drop_table("master_hypestat_profiles")
    op.drop_index("ix_master_pagespeed_latest", table_name="master_pagespeed_scans")
    op.drop_index(
        "ix_master_pagespeed_scans_master_website_id",
        table_name="master_pagespeed_scans",
    )
    op.drop_table("master_pagespeed_scans")
    op.drop_index(
        "ix_master_website_crawls_latest",
        table_name="master_website_crawls",
    )
    op.drop_index(
        "ix_master_website_crawls_master_website_id",
        table_name="master_website_crawls",
    )
    op.drop_table("master_website_crawls")
    op.drop_column("master_websites", "ahrefs_domain_rating_fetched_at")
    op.drop_column("master_websites", "ahrefs_domain_rating_license_url")
    op.drop_column("master_websites", "ahrefs_domain_rating")
    op.drop_column("master_websites", "favicon_url")
    op.drop_column("master_websites", "language")
    op.drop_column("master_websites", "site_topic")
    op.drop_column("master_websites", "page_type")
    op.drop_column("master_websites", "category")
