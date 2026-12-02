import asyncio
from datetime import datetime, timezone
from itertools import count

import httpx
from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.http_clients import async_http_client
from app.models import WebsiteCrawl
from app.schemas.website_crawl import CrawlPageClassification
from app.services.application_settings import get_crawl_settings
from app.services.contact_import import add_crawl_contacts
from app.services.crawl_storage import (
    CRAWL_DOCUMENT_SCHEMA_VERSION,
    load_crawl_document,
    remove_relational_crawl_fields,
    stage_crawl_document,
)
from app.services.public_url import _normalize_website_url
from app.services.website_registry import upsert_website


CRAWLER_FAILURE_CODES = {
    "dns_resolution",
    "connection_refused",
    "timeout",
    "blocked",
}
CRAWLER_SERVICE_RETRY_DELAYS_SECONDS = (15, 30, 60)
RETRYABLE_CRAWLER_SERVICE_STATUS_CODES = {502, 503, 504}
_crawler_service_index = count()


def _crawler_service_base_urls() -> tuple[str, ...]:
    configured_urls = settings.crawler_service_urls
    if configured_urls is None or not configured_urls.strip():
        return (settings.crawler_service_url.rstrip("/"),)

    urls = []
    for configured_url in configured_urls.split(","):
        url = configured_url.strip().rstrip("/")
        if not url:
            continue
        if url.casefold().endswith("/health"):
            url = url[:-len("/health")].rstrip("/")
        urls.append(url)
    if not urls:
        raise ValueError(
            "WEB_CRAWLER_SERVICE_URLS must contain at least one URL.",
        )
    return tuple(dict.fromkeys(urls))


def _next_crawler_service_url() -> str:
    urls = _crawler_service_base_urls()
    return urls[next(_crawler_service_index) % len(urls)]


async def _post_to_crawler_service(
    service_url: str,
    payload: dict[str, object],
) -> httpx.Response:
    attempt = 0
    while True:
        try:
            async with async_http_client(timeout=90.0) as client:
                response = await client.post(service_url, json=payload)
        except httpx.TimeoutException as exc:
            if attempt >= len(CRAWLER_SERVICE_RETRY_DELAYS_SECONDS):
                raise HTTPException(
                    status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                    detail="The website crawler service timed out.",
                ) from exc
        except httpx.RequestError as exc:
            if attempt >= len(CRAWLER_SERVICE_RETRY_DELAYS_SECONDS):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="The website crawler service is unavailable.",
                ) from exc
        else:
            if (
                response.status_code
                not in RETRYABLE_CRAWLER_SERVICE_STATUS_CODES
                or attempt >= len(CRAWLER_SERVICE_RETRY_DELAYS_SECONDS)
            ):
                return response

        await asyncio.sleep(CRAWLER_SERVICE_RETRY_DELAYS_SECONDS[attempt])
        attempt += 1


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


async def crawl_website(
    website_url: str,
    max_pages: int | None = None,
    max_depth: int | None = None,
) -> CrawlData:
    service_url = f"{_next_crawler_service_url()}/crawl"
    payload: dict[str, object] = {"website_url": website_url}
    if max_pages is not None:
        payload["max_pages"] = max_pages
    if max_depth is not None:
        payload["max_depth"] = max_depth
    response = await _post_to_crawler_service(service_url, payload)

    if response.is_error:
        try:
            error_data = response.json()
        except ValueError:
            error_data = None
        detail = (
            error_data.get("detail")
            if isinstance(error_data, dict)
            else None
        )
        failure_code = (
            error_data.get("code")
            if isinstance(error_data, dict)
            else None
        )
        headers = (
            {"X-Crawler-Failure-Code": failure_code}
            if failure_code in CRAWLER_FAILURE_CODES
            else None
        )
        raise HTTPException(
            status_code=response.status_code,
            detail=detail or "The website crawler service failed.",
            headers=headers,
        )

    try:
        response_data = response.json()
        return CrawlData.model_validate(response_data)
    except (ValidationError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The website crawler service returned an invalid response.",
        ) from exc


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


async def crawl_and_persist(
    website_url: str,
    db: Session,
) -> WebsiteCrawl:
    crawl_settings = get_crawl_settings(db)
    crawl_data = await crawl_website(
        website_url,
        max_pages=crawl_settings.max_pages,
        max_depth=crawl_settings.max_depth,
    )
    return await run_in_threadpool(_persist_crawl, crawl_data, db)
