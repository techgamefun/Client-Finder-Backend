"""Add structured services associated with websites.

Revision ID: b9c84e7216af
Revises: a9d8c7e6f5b4
"""

from alembic import op
import sqlalchemy as sa


revision = "b9c84e7216af"
down_revision = "a9d8c7e6f5b4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "service_types",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("normalized_name", sa.String(length=100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "length(name) > 0 AND length(normalized_name) > 0",
            name="ck_service_types_name_nonempty",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "normalized_name",
            name="uq_service_types_normalized_name",
        ),
    )
    op.create_table(
        "website_services",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("website_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("service_type_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency_code", sa.String(length=3), nullable=True),
        sa.Column("price_basis", sa.String(length=32), nullable=True),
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
        sa.CheckConstraint(
            "direction IN ('offers', 'seeks')",
            name="ck_website_services_direction",
        ),
        sa.CheckConstraint(
            "amount IS NULL OR amount >= 0",
            name="ck_website_services_amount_nonnegative",
        ),
        sa.CheckConstraint(
            "(amount IS NULL AND currency_code IS NULL) OR "
            "(amount IS NOT NULL AND currency_code IS NOT NULL)",
            name="ck_website_services_amount_currency_pair",
        ),
        sa.CheckConstraint(
            "currency_code IS NULL OR length(currency_code) = 3",
            name="ck_website_services_currency_code_length",
        ),
        sa.CheckConstraint(
            "price_basis IS NULL OR (amount IS NOT NULL AND price_basis IN "
            "('hourly', 'per_project', 'monthly', 'yearly', 'per_unit', "
            "'one_time'))",
            name="ck_website_services_price_basis",
        ),
        sa.ForeignKeyConstraint(
            ["service_type_id"],
            ["service_types.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["website_id"],
            ["websites.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_website_services_website_id",
        "website_services",
        ["website_id"],
    )
    op.create_index(
        "ix_website_services_service_type_id",
        "website_services",
        ["service_type_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_website_services_service_type_id",
        table_name="website_services",
    )
    op.drop_index(
        "ix_website_services_website_id",
        table_name="website_services",
    )
    op.drop_table("website_services")
    op.drop_table("service_types")
