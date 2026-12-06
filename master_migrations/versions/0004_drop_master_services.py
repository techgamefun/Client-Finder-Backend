"""remove user-specific website services from shared catalog

Revision ID: 0004_drop_master_services
Revises: 0003_move_master_json_analytics
Create Date: 2026-12-05
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_drop_master_services"
down_revision: Union[str, Sequence[str], None] = "0003_move_master_json_analytics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("master_website_services")


def downgrade() -> None:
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
