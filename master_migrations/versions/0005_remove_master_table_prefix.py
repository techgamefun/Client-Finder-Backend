"""remove master prefix from shared database table names

Revision ID: 0005_remove_master_table_prefix
Revises: 0004_drop_master_services
Create Date: 2026-12-11 23:56:00.000000
"""

from typing import Sequence, Union

from alembic import op


revision: str = "0005_remove_master_table_prefix"
down_revision: Union[str, Sequence[str], None] = "0004_drop_master_services"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TABLE_RENAMES = (
    ("master_websites", "websites"),
    ("master_website_crawls", "website_crawls"),
    ("master_pagespeed_scans", "pagespeed_scans"),
    ("master_hypestat_profiles", "hypestat_profiles"),
    ("master_ahrefs_metrics", "ahrefs_metrics"),
    ("master_corpus_analyses", "corpus_analyses"),
    ("master_corpus_words", "corpus_words"),
)


def upgrade() -> None:
    for old_name, new_name in _TABLE_RENAMES:
        op.rename_table(old_name, new_name)


def downgrade() -> None:
    for old_name, new_name in reversed(_TABLE_RENAMES):
        op.rename_table(new_name, old_name)
