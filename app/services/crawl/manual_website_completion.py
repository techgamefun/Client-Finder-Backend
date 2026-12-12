from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import (
    PageSpeedScanJob,
    Website,
    WebsiteAhrefsDomainRatingJob,
    WebsiteCrawlJob,
    WebsiteHypeStatFetchJob,
)
from app.schemas.website_crawl import (
    ManualEnrichmentStatus,
    ManualWebsiteCrawlCompletionRequest,
    ManualWebsiteCrawlCompletionResponse,
)
from app.services.contact_import import add_crawl_contacts
from app.services.crawl.crawl_storage import (
    CRAWL_DOCUMENT_SCHEMA_VERSION,
    remove_relational_crawl_fields,
    stage_crawl_document,
)
from app.services.application_settings import (
    get_hypestat_settings,
    get_user_provider_api_key,
)
from app.services.integrations.pagespeed import PAGESPEED_STRATEGIES
from app.services.integrations.pagespeed_jobs import enqueue_pagespeed_jobs
from app.services.websites.website_ahrefs_jobs import (
    enqueue_website_ahrefs_domain_rating_jobs,
)
from app.services.websites.website_hypestat_jobs import enqueue_hypestat_fetch_jobs
from app.services.websites.website_registry import upsert_website
from app.services.websites.master_websites import (
    get_master_analytics_by_ids,
    update_master_website_analytics,
)


async def complete_failed_website_crawl_manually(
    job_id: UUID,
    payload: ManualWebsiteCrawlCompletionRequest,
    db: Session,
) -> ManualWebsiteCrawlCompletionResponse:
    response, ahrefs_job_ids, hypestat_job_ids, pagespeed_job_ids = (
        await run_in_threadpool(
            _complete_failed_website_crawl_manually,
            job_id,
            payload,
            db,
        )
    )
    await enqueue_website_ahrefs_domain_rating_jobs(ahrefs_job_ids)
    await enqueue_hypestat_fetch_jobs(hypestat_job_ids)
    await enqueue_pagespeed_jobs(pagespeed_job_ids)
    return response


def _complete_failed_website_crawl_manually(
    job_id: UUID,
    payload: ManualWebsiteCrawlCompletionRequest,
    db: Session,
) -> tuple[
    ManualWebsiteCrawlCompletionResponse,
    list[UUID],
    list[UUID],
    list[UUID],
]:
    job = db.scalar(
        select(WebsiteCrawlJob)
        .where(WebsiteCrawlJob.id == job_id)
        .with_for_update()
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website indexing job not found.",
        )
    if job.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed website indexing jobs can be completed manually.",
        )

    try:
        now = datetime.now(timezone.utc)
        website = upsert_website(
            db,
            job.website_url,
            category=payload.site_type,
            language=payload.language,
        )
        website.classification_manual = True
        if payload.website_topics:
            website.site_topic = payload.website_topics
        if payload.content_rating is not None or payload.content_tags:
            website.content_rating = payload.content_rating or "UNKNOWN"
            website.content_tags = payload.content_tags
            website.content_classification_manual = True

        crawl = SimpleNamespace(
            id=uuid4(),
            organization_id=website.organization_id,
            website_url=website.website_url,
            source="manual",
            crawled_at=now,
            page_data_object_key=None,
            page_data_schema_version=None,
        )
        document = payload.model_dump(mode="json")
        document.update(
            {
                "schema_version": CRAWL_DOCUMENT_SCHEMA_VERSION,
                "website_url": website.website_url,
                "pages": [],
            }
        )
        remove_relational_crawl_fields(document)
        stage_crawl_document(db, crawl, document)

        website.crawl_id = crawl.id
        add_crawl_contacts(website, payload.emails, payload.phones)
        job.crawl_id = crawl.id
        job.status = "manual"
        job.completed_at = now
        job.updated_at = now

        ahrefs_job_ids, ahrefs_status = _queue_ahrefs_if_needed(
            website,
            job.created_by_user_id,
            now,
            db,
        )
        hypestat_job_ids, hypestat_status = _queue_hypestat_if_needed(
            website,
            job.created_by_user_id,
            db,
        )
        pagespeed_job_ids, pagespeed_status = _queue_pagespeed_if_needed(
            website,
            job.created_by_user_id,
            db,
        )
        db.commit()
        if website.master_website_id is None:
            raise RuntimeError(
                "Manually completed website has no master catalog identity."
            )
        update_master_website_analytics(
            website.master_website_id,
            "site_topic",
            payload.website_topics,
            tenant_db=db,
        )
        if payload.content_rating is not None or payload.content_tags:
            update_master_website_analytics(
                website.master_website_id,
                "content_rating",
                website.content_rating,
                tenant_db=db,
            )
            update_master_website_analytics(
                website.master_website_id,
                "content_tags",
                website.content_tags,
                tenant_db=db,
            )
            update_master_website_analytics(
                website.master_website_id,
                "content_classification_manual",
                True,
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
                "site_type": payload.site_type,
                "website_topics": payload.website_topics,
                "content_rating": payload.content_rating,
                "content_tags": payload.content_tags,
                "language": payload.language,
            },
            tenant_db=db,
        )
    except Exception:
        db.rollback()
        raise

    return (
        ManualWebsiteCrawlCompletionResponse(
            job_id=job.id,
            website_id=website.id,
            crawl_id=crawl.id,
            status="manual",
            ahrefs_domain_rating=ahrefs_status,
            hypestat=hypestat_status,
            pagespeed=pagespeed_status,
        ),
        ahrefs_job_ids,
        hypestat_job_ids,
        pagespeed_job_ids,
    )


def _queue_ahrefs_if_needed(
    website: Website,
    user_id: UUID | None,
    now: datetime,
    db: Session,
) -> tuple[list[UUID], ManualEnrichmentStatus]:
    analytics = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    master_data = (
        analytics.get(website.master_website_id, {})
        if website.master_website_id is not None
        else {}
    )
    ahrefs = master_data.get("ahrefs")
    if isinstance(ahrefs, dict) and ahrefs.get("domain_rating") is not None:
        return [], "already_available"
    active_job = db.scalar(
        select(WebsiteAhrefsDomainRatingJob.id).where(
            WebsiteAhrefsDomainRatingJob.website_id == website.id,
            WebsiteAhrefsDomainRatingJob.status.in_(("queued", "running")),
        )
    )
    if active_job is not None:
        return [], "already_queued"
    if user_id is None or not get_user_provider_api_key(
        db,
        "ahrefs",
        user_id=user_id,
    ):
        return [], "not_configured"
    job = WebsiteAhrefsDomainRatingJob(
        website_id=website.id,
        source_crawled_at=now,
        created_by_user_id=user_id,
    )
    db.add(job)
    db.flush()
    return [job.id], "queued"


def _queue_hypestat_if_needed(
    website: Website,
    user_id: UUID | None,
    db: Session,
) -> tuple[list[UUID], ManualEnrichmentStatus]:
    analytics = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    profile = (
        analytics.get(website.master_website_id, {}).get("hypestat")
        if website.master_website_id is not None
        else None
    )
    if (
        isinstance(profile, dict)
        and profile.get("status") == "succeeded"
        and profile.get("payload") is not None
    ):
        return [], "already_available"
    active_job = db.scalar(
        select(WebsiteHypeStatFetchJob.id).where(
            WebsiteHypeStatFetchJob.website_id == website.id,
            WebsiteHypeStatFetchJob.status.in_(("queued", "running")),
        )
    )
    if active_job is not None:
        return [], "already_queued"
    if not get_hypestat_settings(db).auto_fetch_enabled:
        return [], "disabled"
    if user_id is None or not get_user_provider_api_key(
        db,
        "hypestat",
        user_id=user_id,
    ):
        return [], "not_configured"

    job = WebsiteHypeStatFetchJob(
        website_id=website.id,
        created_by_user_id=user_id,
    )
    db.add(job)
    db.flush()
    return [job.id], "queued"


def _queue_pagespeed_if_needed(
    website: Website,
    user_id: UUID | None,
    db: Session,
) -> tuple[list[UUID], ManualEnrichmentStatus]:
    analytics = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    scans = (
        analytics.get(website.master_website_id, {}).get("pagespeed_scans")
        if website.master_website_id is not None
        else None
    )
    completed = {
        scan["strategy"]
        for scan in scans.values()
        if isinstance(scan, dict) and scan.get("strategy") in ("desktop", "mobile")
    } if isinstance(scans, dict) else set()
    active = set(
        db.scalars(
            select(PageSpeedScanJob.strategy).where(
                PageSpeedScanJob.website_id == website.id,
                PageSpeedScanJob.status.in_(("queued", "running")),
            )
        ).all()
    )
    missing = [
        strategy
        for strategy in PAGESPEED_STRATEGIES
        if strategy not in completed and strategy not in active
    ]
    if not missing:
        return [], "already_queued" if active else "already_available"
    if user_id is None or not get_user_provider_api_key(
        db,
        "pagespeed",
        user_id=user_id,
    ):
        return [], "not_configured"

    jobs = [
        PageSpeedScanJob(
            website_id=website.id,
            website_url=website.website_url,
            strategy=strategy,
            created_by_user_id=user_id,
        )
        for strategy in missing
    ]
    db.add_all(jobs)
    db.flush()
    return [job.id for job in jobs], "queued"
