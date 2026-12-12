from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Website
from app.schemas.content import ContentRating, ContentTag
from app.schemas.website_crawl import CrawlPageClassification
from app.services.contact_import import add_crawl_contacts
from app.services.crawl.crawl_storage import (
    CRAWL_DOCUMENT_SCHEMA_VERSION,
    load_crawl_document,
    remove_relational_crawl_fields,
    stage_crawl_document,
)
from app.services.public_url import _normalize_website_url
from app.services.websites.master_websites import (
    get_master_analytics_by_ids,
    update_master_website_analytics,
)
from app.services.websites.website_registry import upsert_website, website_favicon_url


class CrawlData(BaseModel):
    model_config = ConfigDict(frozen=True)

    website_url: str
    site_type: str | None = None
    website_topics: list[str] = Field(default_factory=list)
    content_rating: ContentRating | None = None
    content_tags: list[ContentTag] = Field(default_factory=list)
    language: str | None = None
    home_page_url: str | None = None
    home_content: str | None = None
    about_page_url: str | None
    about_content: str | None
    blog_page_url: str | None = None
    blog_content: str | None = None
    service_page_url: str | None = None
    service_content: str | None = None
    contact_page_url: str | None
    contact_content: str | None
    goals_page_url: str | None
    goals_content: str | None
    emails: list[str] = Field(default_factory=list)
    social_links: list[str] = Field(default_factory=list)
    phones: list[str] = Field(default_factory=list)
    company_links: list[tuple[str, str]] = Field(default_factory=list)
    pages: list[CrawlPageClassification] = Field(default_factory=list)


def _persist_crawl(
    data: CrawlData,
    db: Session,
    *,
    discovery_source: str = "manual",
    discovery_provider: str | None = None,
    registry_website_url: str | None = None,
) -> Any:
    for attempt in range(2):
        try:
            crawled_at = datetime.now(timezone.utc)
            crawl_id = uuid4()
            website = upsert_website(
                db,
                registry_website_url or data.website_url,
                discovery_source=discovery_source,
                discovery_provider=discovery_provider,
                category=data.site_type,
                crawl_id=crawl_id,
                language=data.language,
                favicon_url=website_favicon_url(
                    registry_website_url or data.website_url
                ),
            )
            add_crawl_contacts(website, data.emails, data.phones)
            if data.website_topics and not website.site_topic:
                website.site_topic = data.website_topics
            if (
                data.content_rating is not None
                and not website.content_classification_manual
            ):
                website.content_rating = data.content_rating
                website.content_tags = data.content_tags
            db.flush()
            crawl = SimpleNamespace(
                organization_id=website.organization_id,
                id=crawl_id,
                website_url=website.website_url,
                source="crawler",
                crawled_at=crawled_at,
                site_type=data.site_type,
                page_data_object_key=None,
                page_data_schema_version=None,
            )
            document = data.model_dump(mode="json")
            document["schema_version"] = CRAWL_DOCUMENT_SCHEMA_VERSION
            remove_relational_crawl_fields(document)
            stage_crawl_document(db, crawl, document)
            db.commit()
            if website.master_website_id is None:
                raise RuntimeError(
                    "Persisted website is missing its master catalog identity."
                )
            if data.website_topics:
                update_master_website_analytics(
                    website.master_website_id,
                    "site_topic",
                    data.website_topics,
                    tenant_db=db,
                )
            if data.content_rating is not None:
                update_master_website_analytics(
                    website.master_website_id,
                    "content_rating",
                    data.content_rating,
                    tenant_db=db,
                )
                update_master_website_analytics(
                    website.master_website_id,
                    "content_tags",
                    data.content_tags,
                    tenant_db=db,
                )
            update_master_website_analytics(
                website.master_website_id,
                "crawl",
                {
                    "id": str(crawl.id),
                    "website_url": crawl.website_url,
                    "crawled_at": crawl.crawled_at.isoformat(),
                    "source": crawl.source,
                    "object_key": crawl.page_data_object_key,
                    "schema_version": crawl.page_data_schema_version,
                    "site_type": data.site_type,
                    "website_topics": data.website_topics,
                    "content_rating": data.content_rating,
                    "content_tags": data.content_tags,
                    "language": data.language,
                },
                tenant_db=db,
            )
            return crawl
        except IntegrityError:
            db.rollback()
            if attempt == 1:
                raise
        except Exception:
            db.rollback()
            raise

    raise RuntimeError("Could not persist website crawl after retry.")


def get_website_crawl(
    website_url: str,
    db: Session,
) -> dict[str, Any] | None:
    canonical_url = _normalize_website_url(website_url)
    website = db.scalar(
        select(Website)
        .where(Website.website_url == canonical_url)
        .limit(1)
    )
    if website is None or website.master_website_id is None:
        return None
    analytics = get_master_analytics_by_ids([website.master_website_id])
    crawl = analytics.get(website.master_website_id, {}).get("latest_crawl")
    return crawl if isinstance(crawl, dict) else None


def get_crawl_document(crawl: Any) -> dict[str, object]:
    object_key = (
        crawl.get("object_key")
        if isinstance(crawl, dict)
        else getattr(crawl, "page_data_object_key", None)
    )
    return load_crawl_document(object_key)


