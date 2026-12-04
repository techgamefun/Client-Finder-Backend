from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import WebsiteCrawl
from app.schemas.website_crawl import CrawlPageClassification
from app.services.contact_import import add_crawl_contacts
from app.services.crawl_storage import (
    CRAWL_DOCUMENT_SCHEMA_VERSION,
    load_crawl_document,
    remove_relational_crawl_fields,
    stage_crawl_document,
)
from app.services.public_url import _normalize_website_url
from app.services.website_registry import upsert_website


class CrawlData(BaseModel):
    model_config = ConfigDict(frozen=True)

    website_url: str
    site_type: str | None = None
    website_topics: list[str] = Field(default_factory=list)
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
) -> WebsiteCrawl:
    for attempt in range(2):
        try:
            crawl = db.scalar(
                select(WebsiteCrawl)
                .where(WebsiteCrawl.website_url == data.website_url)
                .limit(1)
            )
            if crawl is None:
                crawl = WebsiteCrawl(website_url=data.website_url)
                db.add(crawl)
                db.flush()

            crawl.source = "crawler"
            crawl.crawled_at = datetime.now(timezone.utc)
            website = upsert_website(
                db,
                registry_website_url or crawl.website_url,
                discovery_source=discovery_source,
                discovery_provider=discovery_provider,
                category=data.site_type,
                crawl_id=crawl.id,
                language=data.language,
            )
            add_crawl_contacts(website, data.emails, data.phones)
            if data.website_topics and not website.site_topic:
                website.site_topic = data.website_topics
            db.flush()
            document = data.model_dump(mode="json")
            document["schema_version"] = CRAWL_DOCUMENT_SCHEMA_VERSION
            remove_relational_crawl_fields(document)
            stage_crawl_document(db, crawl, document)
            db.commit()
            db.refresh(crawl)
            return crawl
        except IntegrityError:
            db.rollback()
            if attempt == 1:
                raise
        except Exception:
            db.rollback()
            raise

    raise RuntimeError("Could not persist website crawl after retry.")


def get_website_crawl(website_url: str, db: Session) -> WebsiteCrawl | None:
    canonical_url = _normalize_website_url(website_url)
    return db.scalar(
        select(WebsiteCrawl).where(WebsiteCrawl.website_url == canonical_url)
    )


def get_crawl_document(crawl: WebsiteCrawl) -> dict[str, object]:
    return load_crawl_document(crawl.page_data_object_key)


