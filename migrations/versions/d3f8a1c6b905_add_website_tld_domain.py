"""add website tld domain

Revision ID: d3f8a1c6b905
Revises: e7b1d4a9c602
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import tldextract


revision: str = "d3f8a1c6b905"
down_revision: Union[str, Sequence[str], None] = "e7b1d4a9c602"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TLD_EXTRACTOR = tldextract.TLDExtract(suffix_list_urls=())


def upgrade() -> None:
    op.add_column(
        "websites",
        sa.Column(
            "tld_domain",
            sa.String(length=63),
            nullable=False,
            server_default="",
        ),
    )

    bind = op.get_bind()
    websites = sa.table(
        "websites",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("domain", sa.String(length=255)),
        sa.column("tld_domain", sa.String(length=63)),
    )
    rows = bind.execute(
        sa.select(websites.c.id, websites.c.domain).where(
            websites.c.tld_domain == ""
        )
    ).yield_per(1000)
    updates = []
    for row in rows:
        updates.append(
            {
                "b_id": row.id,
                "b_tld_domain": _TLD_EXTRACTOR(row.domain).suffix.lower(),
            }
        )
        if len(updates) == 1000:
            bind.execute(
                websites.update()
                .where(websites.c.id == sa.bindparam("b_id"))
                .values(tld_domain=sa.bindparam("b_tld_domain")),
                updates,
            )
            updates.clear()
    if updates:
        bind.execute(
            websites.update()
            .where(websites.c.id == sa.bindparam("b_id"))
            .values(tld_domain=sa.bindparam("b_tld_domain")),
            updates,
        )

    op.create_index(
        "ix_websites_organization_tld_domain",
        "websites",
        ["organization_id", "tld_domain"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_websites_organization_tld_domain",
        table_name="websites",
    )
    op.drop_column("websites", "tld_domain")
