"""move shared analytics out of tenant databases

Revision ID: f7e2a6c4b8d1
Revises: d9e2f6a1c4b8
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f7e2a6c4b8d1"
down_revision: Union[str, Sequence[str], None] = "d9e2f6a1c4b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_LEGACY_TABLES = (
    "website_crawls",
    "pagespeed_scans",
    "website_hypestat_profiles",
    "website_ahrefs_metrics",
    "website_corpus_analyses",
)


def _drop_result_foreign_keys(table_name: str, column_name: str, target: str) -> None:
    inspector = sa.inspect(op.get_bind())
    if table_name not in inspector.get_table_names():
        return
    for constraint in inspector.get_foreign_keys(table_name):
        if (
            constraint.get("constrained_columns") == [column_name]
            and constraint.get("referred_table") == target
        ):
            op.drop_constraint(
                constraint["name"],
                table_name,
                type_="foreignkey",
            )


def upgrade() -> None:
    connection = op.get_bind()
    tables = set(sa.inspect(connection).get_table_names())
    if "website_crawls" in tables:
        incomplete = connection.execute(
            sa.text(
                "SELECT count(*) FROM website_crawls "
                "WHERE page_data_schema_version IS DISTINCT FROM 3 "
                "OR page_data_object_key IS NULL"
            )
        ).scalar_one()
        if incomplete:
            raise RuntimeError(
                "Crawl documents must be backfilled to B2 before moving "
                "analytics tables. Run the website crawler worker with "
                "--backfill-crawl-pages, then retry the migration."
            )

    op.create_table(
        "website_ahrefs_usage",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("organization_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("units_used", sa.Integer(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.id"],
            name="fk_website_ahrefs_usage_created_by_user_id_users",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_website_ahrefs_usage_organization_id_organizations",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            name="fk_website_ahrefs_usage_website_id_websites",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_website_ahrefs_usage"),
    )
    op.create_index(
        "ix_website_ahrefs_usage_org_user_fetched_at",
        "website_ahrefs_usage",
        ["organization_id", "created_by_user_id", "fetched_at"],
    )
    if "website_ahrefs_metrics" in tables:
        connection.execute(
            sa.text(
                "INSERT INTO website_ahrefs_usage "
                "(id, organization_id, created_by_user_id, website_id, "
                "units_used, fetched_at) "
                "SELECT id, organization_id, created_by_user_id, website_id, "
                "units_used, fetched_at FROM website_ahrefs_metrics"
            )
        )

    _drop_result_foreign_keys("websites", "crawl_id", "website_crawls")
    _drop_result_foreign_keys(
        "website_crawl_jobs",
        "crawl_id",
        "website_crawls",
    )
    _drop_result_foreign_keys(
        "website_classification_jobs",
        "source_crawl_id",
        "website_crawls",
    )
    _drop_result_foreign_keys(
        "pagespeed_scan_jobs",
        "scan_id",
        "pagespeed_scans",
    )
    for table_name in _LEGACY_TABLES:
        if table_name in tables:
            op.drop_table(table_name)


def downgrade() -> None:
    raise RuntimeError(
        "The tenant analytics tables were removed after copying their data "
        "to the master database. Restore a database backup before downgrading."
    )
