"""optimize database access for million-website scale

Revision ID: c1a8f4e7d2b9
Revises: 4d8c2f6a1b39
Create Date: 2026-12-10
"""

from typing import Sequence, Union

from alembic import op


revision: str = "c1a8f4e7d2b9"
down_revision: Union[str, Sequence[str], None] = "4d8c2f6a1b39"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_websites_org_created_at_id",
        "websites",
        ["organization_id", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_crawl_jobs_org_status_created_at",
        "website_crawl_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_website_crawl_jobs_queued_created_at",
        "website_crawl_jobs",
        ["created_at"],
        unique=False,
        postgresql_where="status = 'queued'",
    )
    op.create_index(
        "ix_pagespeed_jobs_org_status_created_at",
        "pagespeed_scan_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_corpus_jobs_org_status_created_at",
        "website_corpus_analysis_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_ahrefs_jobs_org_status_created_at",
        "website_ahrefs_domain_rating_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_hypestat_jobs_org_status_created_at",
        "website_hypestat_fetch_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.create_index(
        "ix_classification_jobs_org_status_created_at",
        "website_classification_jobs",
        ["organization_id", "status", "created_at", "id"],
        unique=False,
    )
    op.drop_constraint(
        "uq_websites_organization_url",
        "websites",
        type_="unique",
    )


def downgrade() -> None:
    op.create_unique_constraint(
        "uq_websites_organization_url",
        "websites",
        ["organization_id", "website_url"],
    )
    op.drop_index(
        "ix_classification_jobs_org_status_created_at",
        table_name="website_classification_jobs",
    )
    op.drop_index(
        "ix_hypestat_jobs_org_status_created_at",
        table_name="website_hypestat_fetch_jobs",
    )
    op.drop_index(
        "ix_ahrefs_jobs_org_status_created_at",
        table_name="website_ahrefs_domain_rating_jobs",
    )
    op.drop_index(
        "ix_corpus_jobs_org_status_created_at",
        table_name="website_corpus_analysis_jobs",
    )
    op.drop_index(
        "ix_pagespeed_jobs_org_status_created_at",
        table_name="pagespeed_scan_jobs",
    )
    op.drop_index(
        "ix_website_crawl_jobs_queued_created_at",
        table_name="website_crawl_jobs",
    )
    op.drop_index(
        "ix_crawl_jobs_org_status_created_at",
        table_name="website_crawl_jobs",
    )
    op.drop_index(
        "ix_websites_org_created_at_id",
        table_name="websites",
    )
