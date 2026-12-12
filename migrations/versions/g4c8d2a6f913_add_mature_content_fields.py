"""add mature content fields

Revision ID: g4c8d2a6f913
Revises: c8e4b6a1d902
Create Date: 2026-12-12 02:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "g4c8d2a6f913"
down_revision: Union[str, Sequence[str], None] = "c8e4b6a1d902"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("websites")
    }

    if "content_rating" not in columns:
        op.add_column(
            "websites",
            sa.Column("content_rating", sa.String(length=16), nullable=True),
        )
    if "content_tags" not in columns:
        op.add_column(
            "websites",
            sa.Column(
                "content_tags",
                sa.JSON(),
                nullable=False,
                server_default="[]",
            ),
        )
    if "content_classification_manual" not in columns:
        op.add_column(
            "websites",
            sa.Column(
                "content_classification_manual",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )

    constraints = {
        constraint["name"]
        for constraint in sa.inspect(bind).get_check_constraints("websites")
    }
    if "ck_websites_content_rating_allowed" not in constraints:
        constraint_sql = (
            "content_rating IS NULL OR content_rating IN "
            "('ALL_AGES', '13_PLUS', '18_PLUS', 'UNKNOWN')"
        )
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("websites") as batch_op:
                batch_op.create_check_constraint(
                    "ck_websites_content_rating_allowed",
                    constraint_sql,
                )
        else:
            op.create_check_constraint(
                "ck_websites_content_rating_allowed",
                "websites",
                constraint_sql,
            )


def downgrade() -> None:
    op.drop_constraint(
        "ck_websites_content_rating_allowed",
        "websites",
        type_="check",
    )
    op.drop_column("websites", "content_classification_manual")
    op.drop_column("websites", "content_tags")
    op.drop_column("websites", "content_rating")
