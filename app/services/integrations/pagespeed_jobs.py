import logging
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import (
    PageSpeedScanJob,
    UserProviderCredential,
    Website,
)
from app.schemas.job_queue import (
    BatchJobRetryFailure,
    BatchJobRetryResponse,
    JobQueueStatusSummary,
    QueueJobsPageResponse,
)
from app.schemas.pagespeed import PageSpeedScanJobResponse
from app.schemas.website import WebsiteBulkEnrichmentResponse
from app.services.normalization import normalize_domain
from app.services.application_settings import get_user_provider_api_key
from app.services.integrations.pagespeed import PAGESPEED_STRATEGIES
from app.services.redis_queue import (
    RedisQueueError,
    enqueue_pagespeed_jobs as push_pagespeed_jobs,
)
from app.services.websites.master_websites import get_master_analytics_by_ids


logger = logging.getLogger(__name__)
MISSING_PAGESPEED_KEY = (
    "The user who created this PageSpeed job must configure a Google "
    "PageSpeed API key before it can be queued."
)


def create_website_pagespeed_jobs(
    website_url: str,
    db: Session,
) -> list[UUID]:
    domain = normalize_domain(website_url)
    if domain is None:
        raise ValueError("A valid website domain is required for PageSpeed scans.")

    website = db.scalar(
        select(Website).where(Website.domain == domain).limit(1)
    )
    if website is None:
        raise RuntimeError(
            f"Website registry record for {domain} was not created by the crawl."
        )
    jobs = [
        PageSpeedScanJob(
            website_id=website.id,
            website_url=website.website_url,
            strategy=strategy,
        )
        for strategy in PAGESPEED_STRATEGIES
    ]
    db.add_all(jobs)
    db.flush()
    return [job.id for job in jobs]


async def queue_missing_website_pagespeed_scans(
    db: Session,
) -> WebsiteBulkEnrichmentResponse:
    response, job_ids = await run_in_threadpool(
        _queue_missing_website_pagespeed_scans,
        db,
    )
    await enqueue_pagespeed_jobs(job_ids)
    return response


def _queue_missing_website_pagespeed_scans(
    db: Session,
) -> tuple[WebsiteBulkEnrichmentResponse, list[UUID]]:
    websites = db.scalars(select(Website).order_by(Website.id)).all()
    if not websites:
        return (
            WebsiteBulkEnrichmentResponse(
                website_count=0,
                queued_website_count=0,
                queued_job_count=0,
                missing_website_count=0,
                in_progress_job_count=0,
                skipped_website_count=0,
            ),
            [],
        )

    website_ids = [website.id for website in websites]
    completed_strategies: dict[UUID, set[str]] = {}
    master_data = get_master_analytics_by_ids(
        website.master_website_id
        for website in websites
        if website.master_website_id is not None
    )
    for website in websites:
        if website.master_website_id is None:
            continue
        scans = master_data.get(
            website.master_website_id,
            {},
        ).get("pagespeed_scans")
        if not isinstance(scans, dict):
            continue
        for scan in scans.values():
            if isinstance(scan, dict) and scan.get("strategy") in (
                "desktop",
                "mobile",
            ):
                completed_strategies.setdefault(website.id, set()).add(
                    scan["strategy"],
                )

    active_jobs = db.execute(
        select(PageSpeedScanJob.website_id, PageSpeedScanJob.strategy).where(
            PageSpeedScanJob.website_id.in_(website_ids),
            PageSpeedScanJob.status.in_(("queued", "running")),
        )
    ).all()
    active_strategies: dict[UUID, set[str]] = {}
    for website_id, strategy in active_jobs:
        if website_id is not None:
            active_strategies.setdefault(website_id, set()).add(strategy)

    jobs: list[PageSpeedScanJob] = []
    missing_website_ids: set[UUID] = set()
    in_progress_job_count = 0
    for website in websites:
        for strategy in PAGESPEED_STRATEGIES:
            if strategy in completed_strategies.get(website.id, set()):
                continue
            missing_website_ids.add(website.id)
            if strategy in active_strategies.get(website.id, set()):
                in_progress_job_count += 1
                continue
            jobs.append(
                PageSpeedScanJob(
                    website_id=website.id,
                    website_url=website.website_url,
                    strategy=strategy,
                )
            )

    queued_website_ids = {job.website_id for job in jobs}
    if not jobs:
        return (
            WebsiteBulkEnrichmentResponse(
                website_count=len(websites),
                queued_website_count=0,
                queued_job_count=0,
                missing_website_count=len(missing_website_ids),
                in_progress_job_count=in_progress_job_count,
                skipped_website_count=len(websites),
            ),
            [],
        )
    if not get_user_provider_api_key(db, "pagespeed"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Google PageSpeed is not configured. Add your API key in Settings."
            ),
        )

    db.add_all(jobs)
    db.flush()
    job_ids = [job.id for job in jobs]
    db.commit()
    return (
        WebsiteBulkEnrichmentResponse(
            website_count=len(websites),
            queued_website_count=len(queued_website_ids),
            queued_job_count=len(job_ids),
            missing_website_count=len(missing_website_ids),
            in_progress_job_count=in_progress_job_count,
            skipped_website_count=len(websites) - len(queued_website_ids),
        ),
        job_ids,
    )


async def enqueue_pagespeed_jobs(job_ids: list[UUID]) -> None:
    if not job_ids:
        return

    try:
        await push_pagespeed_jobs([str(job_id) for job_id in job_ids])
    except RedisQueueError:
        logger.exception(
            "Could not dispatch PageSpeed scan jobs; queued jobs will be "
            "picked up by worker recovery."
        )


def serialize_pagespeed_scan_job(
    job: PageSpeedScanJob,
) -> PageSpeedScanJobResponse:
    return PageSpeedScanJobResponse(
        id=job.id,
        website_id=job.website_id,
        website_url=job.website_url,
        strategy=job.strategy,
        status=job.status,
        attempts=job.attempts,
        error=job.error,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
    )


def _job_has_pagespeed_key(job: PageSpeedScanJob, db: Session) -> bool:
    if job.created_by_user_id is None:
        return False
    return bool(
        get_user_provider_api_key(
            db,
            "pagespeed",
            user_id=job.created_by_user_id,
        )
    )


def get_pagespeed_scan_job(
    website_id: UUID,
    job_id: UUID,
    db: Session,
) -> PageSpeedScanJobResponse:
    job = db.scalar(
        select(PageSpeedScanJob).where(
            PageSpeedScanJob.id == job_id,
            PageSpeedScanJob.website_id == website_id,
        )
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PageSpeed scan job not found.",
        )

    return serialize_pagespeed_scan_job(job)


async def retry_pagespeed_scan_job(
    job_id: UUID,
    db: Session,
) -> PageSpeedScanJobResponse:
    job_id, response = await run_in_threadpool(
        _retry_pagespeed_scan_job_sync,
        job_id,
        db,
    )
    await enqueue_pagespeed_jobs([job_id])
    return response


def _retry_pagespeed_scan_job_sync(
    job_id: UUID,
    db: Session,
) -> tuple[UUID, PageSpeedScanJobResponse]:
    job = db.scalar(
        select(PageSpeedScanJob)
        .where(PageSpeedScanJob.id == job_id)
        .with_for_update()
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="PageSpeed scan job not found.",
        )
    if job.status != "failed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed PageSpeed scan jobs can be retried.",
        )
    if not _job_has_pagespeed_key(job, db):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=MISSING_PAGESPEED_KEY,
        )

    job.status = "queued"
    job.attempts = 0
    job.error = None
    job.started_at = None
    job.completed_at = None
    db.commit()
    return job.id, serialize_pagespeed_scan_job(job)


async def retry_failed_pagespeed_scan_jobs(
    job_ids: list[UUID],
    db: Session,
) -> BatchJobRetryResponse:
    response, retried_job_ids = await run_in_threadpool(
        _retry_failed_pagespeed_scan_jobs_sync,
        job_ids,
        db,
    )
    if retried_job_ids:
        await enqueue_pagespeed_jobs(retried_job_ids)
    return response


def _retry_failed_pagespeed_scan_jobs_sync(
    job_ids: list[UUID],
    db: Session,
) -> tuple[BatchJobRetryResponse, list[UUID]]:
    unique_job_ids = list(dict.fromkeys(job_ids))
    jobs = db.scalars(
        select(PageSpeedScanJob)
        .where(PageSpeedScanJob.id.in_(unique_job_ids))
        .with_for_update()
    ).all()
    jobs_by_id = {job.id: job for job in jobs}
    retried_job_ids: list[UUID] = []
    failures: list[BatchJobRetryFailure] = []
    now = datetime.now(timezone.utc)

    for job_id in unique_job_ids:
        job = jobs_by_id.get(job_id)
        if job is None:
            failures.append(
                BatchJobRetryFailure(
                    job_id=job_id,
                    message="PageSpeed scan job not found.",
                )
            )
        elif job.status != "failed":
            failures.append(
                BatchJobRetryFailure(
                    job_id=job_id,
                    message="Only failed PageSpeed scan jobs can be retried.",
                )
            )
        elif not _job_has_pagespeed_key(job, db):
            failures.append(
                BatchJobRetryFailure(
                    job_id=job_id,
                    message=MISSING_PAGESPEED_KEY,
                )
            )
        else:
            job.status = "queued"
            job.attempts = 0
            job.error = None
            job.started_at = None
            job.completed_at = None
            job.updated_at = now
            retried_job_ids.append(job_id)

    db.commit()
    return (
        BatchJobRetryResponse(
            retried_job_ids=retried_job_ids,
            failures=failures,
        ),
        retried_job_ids,
    )


def list_pagespeed_scan_jobs(
    db: Session,
    *,
    search: str = "",
    status: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> QueueJobsPageResponse[PageSpeedScanJobResponse]:
    filters = []
    if search:
        filters.append(
            func.lower(PageSpeedScanJob.website_url).contains(
                search.lower(),
                autoescape=True,
            )
        )
    status_counts = dict(
        db.execute(
            select(PageSpeedScanJob.status, func.count())
            .where(*filters)
            .group_by(PageSpeedScanJob.status)
        ).all()
    )
    total_count = (
        status_counts.get(status, 0)
        if status is not None
        else sum(status_counts.values())
    )
    total_pages = max(1, (total_count + page_size - 1) // page_size)
    page = min(page, total_pages)
    if status is not None:
        filters.append(PageSpeedScanJob.status == status)
    jobs = db.scalars(
        select(PageSpeedScanJob)
        .order_by(PageSpeedScanJob.created_at.desc(), PageSpeedScanJob.id.desc())
        .where(*filters)
        .limit(page_size)
        .offset((page - 1) * page_size)
    ).all()
    return QueueJobsPageResponse(
        items=[serialize_pagespeed_scan_job(job) for job in jobs],
        total_count=total_count,
        page=page,
        page_size=page_size,
        status_counts=status_counts,
    )


def summarize_pagespeed_scan_jobs(db: Session) -> JobQueueStatusSummary:
    counts = dict(
        db.execute(
            select(PageSpeedScanJob.status, func.count())
            .where(PageSpeedScanJob.status.in_(("running", "failed")))
            .group_by(PageSpeedScanJob.status)
        ).all()
    )
    return JobQueueStatusSummary(
        running_count=counts.get("running", 0),
        failed_count=counts.get("failed", 0),
    )
