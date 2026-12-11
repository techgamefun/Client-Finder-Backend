"""add website analytics filter index

Revision ID: ad7d5f0b2c91
Revises: c1a8f4e7d2b9
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "ad7d5f0b2c91"
down_revision: Union[str, Sequence[str], None] = "c1a8f4e7d2b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "website_analytics_indexes",
        sa.Column("website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("master_website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("monthly_visits", sa.Integer()),
        sa.Column("referring_domains", sa.Integer()),
        sa.Column("global_rank", sa.Integer()),
        sa.Column("country", sa.String(length=100)),
        sa.Column(
            "backlink_countries",
            postgresql.JSONB(astext_type=sa.Text()),
        ),
        sa.Column(
            "audience_countries",
            postgresql.JSONB(astext_type=sa.Text()),
        ),
        sa.Column("ahrefs_domain_rating", sa.Float()),
        sa.Column("latest_crawled_at", sa.DateTime(timezone=True)),
        sa.Column("pagespeed_desktop_performance", sa.Integer()),
        sa.Column("pagespeed_desktop_accessibility", sa.Integer()),
        sa.Column("pagespeed_desktop_best_practices", sa.Integer()),
        sa.Column("pagespeed_desktop_seo", sa.Integer()),
        sa.Column("pagespeed_mobile_performance", sa.Integer()),
        sa.Column("pagespeed_mobile_accessibility", sa.Integer()),
        sa.Column("pagespeed_mobile_best_practices", sa.Integer()),
        sa.Column("pagespeed_mobile_seo", sa.Integer()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("website_id"),
    )
    op.create_index(
        "ix_website_analytics_indexes_master_website_id",
        "website_analytics_indexes",
        ["master_website_id"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_monthly_visits",
        "website_analytics_indexes",
        ["organization_id", "monthly_visits"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_referring_domains",
        "website_analytics_indexes",
        ["organization_id", "referring_domains"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_global_rank",
        "website_analytics_indexes",
        ["organization_id", "global_rank"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_country",
        "website_analytics_indexes",
        ["organization_id", "country"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_ahrefs_rating",
        "website_analytics_indexes",
        ["organization_id", "ahrefs_domain_rating"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_pagespeed_desktop",
        "website_analytics_indexes",
        ["organization_id", "pagespeed_desktop_performance"],
    )
    op.create_index(
        "ix_website_analytics_indexes_org_pagespeed_mobile",
        "website_analytics_indexes",
        ["organization_id", "pagespeed_mobile_performance"],
    )
def downgrade() -> None:
    op.drop_table("website_analytics_indexes")
