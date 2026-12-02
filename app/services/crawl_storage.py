import gzip
import json
import logging
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException, status
from sqlalchemy import event, select
from sqlalchemy.orm import Session, object_session

from app.config import settings
from app.models import Website, WebsiteCrawl


CRAWL_DOCUMENT_SCHEMA_VERSION = 3
_RELATIONAL_CRAWL_FIELDS = (
    "site_type",
    "website_topics",
    "language",
    "emails",
    "phones",
)


class CrawlStorageError(RuntimeError):
    pass


logger = logging.getLogger(__name__)


def new_crawl_object_key(organization_id: UUID, crawl_id: UUID) -> str:
    return (
        f"website-crawls/{organization_id}/{crawl_id}/"
        f"{uuid4()}.json.gz"
    )


def stage_crawl_document(
    db: Session,
    crawl: Any,
    document: dict[str, Any],
) -> None:
    if crawl.organization_id is None:
        raise CrawlStorageError("Crawl organization must be assigned before upload.")
    object_key = new_crawl_object_key(crawl.organization_id, crawl.id)
    upload_crawl_document(object_key, document)

    pending_uploads = db.info.setdefault("crawl_object_uploads", [])
    pending_uploads.append(object_key)
    previous_key = crawl.page_data_object_key
    if previous_key and previous_key != object_key:
        db.info.setdefault("crawl_object_deletions", []).append(previous_key)
    crawl.page_data_object_key = object_key
    crawl.page_data_schema_version = CRAWL_DOCUMENT_SCHEMA_VERSION


def remove_relational_crawl_fields(document: dict[str, Any]) -> None:
    for field in _RELATIONAL_CRAWL_FIELDS:
        document.pop(field, None)


def upload_crawl_document(
    object_key: str,
    document: dict[str, Any],
) -> None:
    client = _get_s3_client()
    payload = gzip.compress(
        json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8",
        ),
    )
    try:
        client.put_object(
            Bucket=_bucket_name(),
            Key=object_key,
            Body=payload,
            ContentType="application/json",
            ContentEncoding="gzip",
            Metadata={"schema-version": str(CRAWL_DOCUMENT_SCHEMA_VERSION)},
        )
    except (BotoCoreError, ClientError) as exc:
        raise CrawlStorageError("Could not upload crawl data to B2.") from exc


def load_crawl_document(object_key: str | None) -> dict[str, Any]:
    if not object_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Crawl data is not available in object storage.",
        )
    try:
        response = _get_s3_client().get_object(
            Bucket=_bucket_name(),
            Key=object_key,
        )
        body = response["Body"].read()
    except (BotoCoreError, ClientError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not load crawl data from object storage.",
        ) from exc
    finally:
        if "response" in locals():
            response["Body"].close()

    try:
        document = json.loads(gzip.decompress(body))
    except (OSError, EOFError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stored crawl data is invalid or incomplete.",
        ) from exc
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != CRAWL_DOCUMENT_SCHEMA_VERSION
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Stored crawl data has not been migrated to the current format.",
        )
    return document


def load_crawl_response(crawl: WebsiteCrawl):
    from app.schemas.website_crawl import WebsiteCrawlResponse

    document = load_crawl_document(crawl.page_data_object_key)
    document["classification_signals"] = document.get("pages", [])
    session = object_session(crawl)
    site_type = None
    if session is not None:
        site_type = session.scalar(
            select(Website.category)
            .where(Website.crawl_id == crawl.id)
            .limit(1),
        )
    return WebsiteCrawlResponse.model_validate(
        {
            **document,
            "id": crawl.id,
            "source": crawl.source,
            "crawled_at": crawl.crawled_at,
            "site_type": site_type,
        },
    )


def delete_crawl_document(object_key: str) -> None:
    try:
        _get_s3_client().delete_object(Bucket=_bucket_name(), Key=object_key)
    except (BotoCoreError, ClientError) as exc:
        raise CrawlStorageError("Could not delete crawl data from B2.") from exc


@event.listens_for(Session, "after_commit")
def _delete_replaced_crawl_objects(db: Session) -> None:
    object_keys = db.info.pop("crawl_object_deletions", [])
    db.info.pop("crawl_object_uploads", None)
    for object_key in object_keys:
        try:
            delete_crawl_document(object_key)
        except CrawlStorageError:
            logger.exception(
                "Could not delete replaced crawl object after database commit.",
            )


@event.listens_for(Session, "after_rollback")
def _delete_uncommitted_crawl_objects(db: Session) -> None:
    object_keys = db.info.pop("crawl_object_uploads", [])
    db.info.pop("crawl_object_deletions", None)
    for object_key in object_keys:
        try:
            delete_crawl_document(object_key)
        except CrawlStorageError:
            logger.exception(
                "Could not delete uncommitted crawl object after rollback.",
            )


def _bucket_name() -> str:
    if not settings.b2_bucket_name:
        raise CrawlStorageError("B2_BUCKET_NAME is not configured.")
    return settings.b2_bucket_name


@lru_cache(maxsize=1)
def _get_s3_client():
    required = (
        settings.b2_s3_endpoint,
        settings.b2_key_id,
        settings.b2_app_key,
        settings.b2_region,
        settings.b2_bucket_name,
    )
    if not all(required):
        raise CrawlStorageError(
            "B2_S3_ENDPOINT, B2_KEY_ID, B2_APP_KEY, B2_REGION, and "
            "B2_BUCKET_NAME must be configured.",
        )
    return boto3.client(
        "s3",
        endpoint_url=settings.b2_s3_endpoint,
        aws_access_key_id=settings.b2_key_id,
        aws_secret_access_key=settings.b2_app_key,
        region_name=settings.b2_region,
        config=BotoConfig(s3={"addressing_style": "path"}),
    )
