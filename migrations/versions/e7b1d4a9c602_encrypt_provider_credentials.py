"""encrypt existing provider credentials

Revision ID: e7b1d4a9c602
Revises: c3d8e1a4b705
Create Date: 2026-12-11 00:00:00.000000
"""

import os
from typing import Sequence, Union

from alembic import op
from cryptography.fernet import Fernet, InvalidToken
import sqlalchemy as sa


revision: str = "e7b1d4a9c602"
down_revision: Union[str, Sequence[str], None] = "c3d8e1a4b705"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {
        column["name"]
        for column in sa.inspect(bind).get_columns("user_provider_credentials")
    }
    if "api_key" in columns:
        op.alter_column(
            "user_provider_credentials",
            "api_key",
            new_column_name="api_key_encrypted",
            existing_type=sa.Text(),
            existing_nullable=False,
        )
    key = os.environ.get("PROVIDER_KEY_ENCRYPTION_KEY")
    if not key:
        raise RuntimeError(
            "PROVIDER_KEY_ENCRYPTION_KEY is required for credential migration."
        )
    fernet = Fernet(key.encode("ascii"))
    credentials = sa.table(
        "user_provider_credentials",
        sa.column("id", sa.Integer()),
        sa.column("api_key_encrypted", sa.Text()),
    )
    rows = bind.execute(
        sa.select(credentials.c.id, credentials.c.api_key_encrypted)
    ).all()
    for row in rows:
        value = row.api_key_encrypted
        try:
            fernet.decrypt(value.encode("ascii"))
        except (InvalidToken, UnicodeDecodeError, UnicodeEncodeError):
            encrypted = fernet.encrypt(value.encode("utf-8")).decode("ascii")
            bind.execute(
                credentials.update()
                .where(credentials.c.id == row.id)
                .values(api_key_encrypted=encrypted)
            )


def downgrade() -> None:
    raise RuntimeError(
        "Provider credentials cannot be downgraded to plaintext."
    )
