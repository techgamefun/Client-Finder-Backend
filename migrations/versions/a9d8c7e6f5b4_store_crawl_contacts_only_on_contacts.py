"""move crawl emails and phones into contacts

Revision ID: a9d8c7e6f5b4
Revises: f6b8c2d3e4a5
Create Date: 2026-11-28 00:00:00.000000
"""

import logging
from typing import Sequence, Union
from uuid import UUID, uuid4

from alembic import op
import sqlalchemy as sa


revision: str = "a9d8c7e6f5b4"
down_revision: Union[str, Sequence[str], None] = "f6b8c2d3e4a5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

BATCH_SIZE = 500
logger = logging.getLogger("alembic.runtime.migration")


def _phone_key(value: str) -> str:
    return "".join(
        character for character in value if character in "0123456789"
    )


def _postgresql_contact_rows(
    bind,
    crawl_ids: list[UUID],
    organization_by_website: dict[UUID, UUID],
) -> list[dict[str, object]]:
    crawl_ids_parameter = sa.bindparam("crawl_ids", expanding=True)
    email_rows = bind.execute(
        sa.text(
            """
            SELECT DISTINCT
                website.id AS website_id,
                lower(btrim(email.value)) AS email
            FROM website_crawls AS crawl
            JOIN websites AS website
              ON website.organization_id = crawl.organization_id
             AND (
                    website.crawl_id = crawl.id
                    OR website.website_url = crawl.website_url
                 )
            CROSS JOIN LATERAL
                json_array_elements_text(crawl.emails) AS email(value)
            WHERE crawl.id IN :crawl_ids
              AND btrim(email.value) <> ''
              AND NOT EXISTS (
                    SELECT 1
                    FROM contacts AS existing
                    WHERE existing.website_id = website.id
                      AND lower(btrim(existing.business_email))
                          = lower(btrim(email.value))
                )
            """
        ).bindparams(crawl_ids_parameter),
        {"crawl_ids": crawl_ids},
    )
    phone_rows = bind.execute(
        sa.text(
            """
            SELECT DISTINCT
                website.id AS website_id,
                btrim(phone.value) AS phone
            FROM website_crawls AS crawl
            JOIN websites AS website
              ON website.organization_id = crawl.organization_id
             AND (
                    website.crawl_id = crawl.id
                    OR website.website_url = crawl.website_url
                 )
            CROSS JOIN LATERAL
                json_array_elements_text(crawl.phones) AS phone(value)
            WHERE crawl.id IN :crawl_ids
              AND btrim(phone.value) <> ''
              AND regexp_replace(btrim(phone.value), '[^0-9]', '', 'g') <> ''
              AND NOT EXISTS (
                    SELECT 1
                    FROM contacts AS existing
                    WHERE existing.website_id = website.id
                      AND regexp_replace(
                            btrim(existing.business_phone),
                            '[^0-9]',
                            '',
                            'g'
                          ) = regexp_replace(
                            btrim(phone.value),
                            '[^0-9]',
                            '',
                            'g'
                          )
                )
            """
        ).bindparams(crawl_ids_parameter),
        {"crawl_ids": crawl_ids},
    )

    new_contacts = []
    seen_emails: set[tuple[UUID, str]] = set()
    seen_phones: set[tuple[UUID, str]] = set()
    for row in email_rows:
        key = (row.website_id, row.email)
        if key in seen_emails:
            continue
        seen_emails.add(key)
        new_contacts.append(
            {
                "id": uuid4(),
                "website_id": row.website_id,
                "organization_id": organization_by_website[row.website_id],
                "name": None,
                "role": None,
                "business_email": row.email,
                "business_phone": None,
                "is_publicly_listed": True,
            }
        )
    for row in phone_rows:
        key = (row.website_id, _phone_key(row.phone))
        if key in seen_phones:
            continue
        seen_phones.add(key)
        new_contacts.append(
            {
                "id": uuid4(),
                "website_id": row.website_id,
                "organization_id": organization_by_website[row.website_id],
                "name": None,
                "role": None,
                "business_email": None,
                "business_phone": row.phone,
                "is_publicly_listed": True,
            }
        )
    return new_contacts


def upgrade() -> None:
    bind = op.get_bind()
    crawls = sa.table(
        "website_crawls",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("organization_id", sa.Uuid(as_uuid=True)),
        sa.column("website_url", sa.String(2000)),
        sa.column("emails", sa.JSON()),
        sa.column("phones", sa.JSON()),
    )
    websites = sa.table(
        "websites",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("organization_id", sa.Uuid(as_uuid=True)),
        sa.column("website_url", sa.String(2000)),
        sa.column("crawl_id", sa.Uuid(as_uuid=True)),
    )
    contacts = sa.table(
        "contacts",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("website_id", sa.Uuid(as_uuid=True)),
        sa.column("organization_id", sa.Uuid(as_uuid=True)),
        sa.column("name", sa.String(200)),
        sa.column("role", sa.String(150)),
        sa.column("business_email", sa.String(320)),
        sa.column("business_phone", sa.String(50)),
        sa.column("is_publicly_listed", sa.Boolean()),
    )

    processed_crawls = 0
    inserted_contacts = 0
    last_crawl_id: UUID | None = None
    logger.info(
        "Starting crawl contact migration in batches of %s.",
        BATCH_SIZE,
    )

    while True:
        crawl_query = sa.select(
            crawls.c.id,
            crawls.c.organization_id,
            crawls.c.website_url,
            crawls.c.emails,
            crawls.c.phones,
        ).order_by(crawls.c.id).limit(BATCH_SIZE)
        if last_crawl_id is not None:
            crawl_query = crawl_query.where(crawls.c.id > last_crawl_id)
        crawl_batch = list(bind.execute(crawl_query))
        if not crawl_batch:
            break

        processed_crawls += len(crawl_batch)
        last_crawl_id = crawl_batch[-1].id
        crawl_data: dict[UUID, tuple[UUID, list[str], list[str]]] = {}
        for crawl in crawl_batch:
            emails = (
                [
                    email.strip().casefold()
                    for email in crawl.emails
                    if isinstance(email, str) and email.strip()
                ]
                if isinstance(crawl.emails, list)
                else []
            )
            phones = (
                [
                    phone.strip()
                    for phone in crawl.phones
                    if isinstance(phone, str) and phone.strip()
                ]
                if isinstance(crawl.phones, list)
                else []
            )
            if emails or phones:
                crawl_data[crawl.id] = (crawl.organization_id, emails, phones)

        new_contacts: list[dict[str, object]] = []
        if crawl_data:
            owner_query = (
                sa.select(crawls.c.id, websites.c.id)
                .select_from(
                    crawls.outerjoin(
                        websites,
                        sa.and_(
                            websites.c.organization_id
                            == crawls.c.organization_id,
                            sa.or_(
                                websites.c.crawl_id == crawls.c.id,
                                websites.c.website_url
                                == crawls.c.website_url,
                            ),
                        ),
                    )
                )
                .where(crawls.c.id.in_(list(crawl_data)))
            )
            website_ids_by_crawl: dict[UUID, set[UUID]] = {}
            for crawl_id, website_id in bind.execute(owner_query):
                if website_id is not None:
                    website_ids_by_crawl.setdefault(crawl_id, set()).add(
                        website_id
                    )

            orphaned_crawls = set(crawl_data) - set(website_ids_by_crawl)
            if orphaned_crawls:
                raise RuntimeError(
                    f"{len(orphaned_crawls)} website crawl record(s) contain "
                    "email/phone data but have no linked website in the same "
                    "organization. No crawl data was removed."
                )

            website_ids = {
                website_id
                for linked_ids in website_ids_by_crawl.values()
                for website_id in linked_ids
            }
            organization_by_website: dict[UUID, UUID] = {}
            for crawl_id, (organization_id, _emails, _phones) in (
                crawl_data.items()
            ):
                for website_id in website_ids_by_crawl[crawl_id]:
                    organization_by_website[website_id] = organization_id

            if bind.dialect.name == "postgresql":
                new_contacts = _postgresql_contact_rows(
                    bind,
                    list(crawl_data),
                    organization_by_website,
                )
            else:
                existing_emails_by_website = {
                    website_id: set() for website_id in website_ids
                }
                existing_phones_by_website = {
                    website_id: set() for website_id in website_ids
                }
                for row in bind.execute(
                    sa.select(
                        contacts.c.website_id,
                        contacts.c.business_email,
                        contacts.c.business_phone,
                    ).where(contacts.c.website_id.in_(list(website_ids)))
                ):
                    if row.business_email:
                        existing_emails_by_website[row.website_id].add(
                            row.business_email.strip().casefold()
                        )
                    if row.business_phone:
                        phone_key = _phone_key(row.business_phone)
                        if phone_key:
                            existing_phones_by_website[row.website_id].add(
                                phone_key
                            )

                for crawl_id, (
                    organization_id,
                    emails,
                    phones,
                ) in crawl_data.items():
                    for website_id in website_ids_by_crawl[crawl_id]:
                        existing_emails = existing_emails_by_website[website_id]
                        existing_phones = existing_phones_by_website[website_id]
                        for email in emails:
                            if email in existing_emails:
                                continue
                            new_contacts.append(
                                {
                                    "id": uuid4(),
                                    "website_id": website_id,
                                    "organization_id": organization_id,
                                    "name": None,
                                    "role": None,
                                    "business_email": email,
                                    "business_phone": None,
                                    "is_publicly_listed": True,
                                }
                            )
                            existing_emails.add(email)

                        for phone in phones:
                            phone_key = _phone_key(phone)
                            if not phone_key or phone_key in existing_phones:
                                continue
                            new_contacts.append(
                                {
                                    "id": uuid4(),
                                    "website_id": website_id,
                                    "organization_id": organization_id,
                                    "name": None,
                                    "role": None,
                                    "business_email": None,
                                    "business_phone": phone,
                                    "is_publicly_listed": True,
                                }
                            )
                            existing_phones.add(phone_key)

        if new_contacts:
            bind.execute(sa.insert(contacts), new_contacts)
            inserted_contacts += len(new_contacts)
        logger.info(
            "Crawl contact migration processed %s crawl records "
            "(%s contacts inserted so far).",
            processed_crawls,
            inserted_contacts,
        )

    logger.info("Removing legacy crawl email and phone columns.")
    with op.batch_alter_table("website_crawls") as batch:
        batch.drop_column("emails")
        batch.drop_column("phones")
    logger.info("Crawl contact migration completed.")


def downgrade() -> None:
    raise RuntimeError(
        "This migration is intentionally irreversible because historical "
        "crawl-level contact snapshots are consolidated into Contact records."
    )
