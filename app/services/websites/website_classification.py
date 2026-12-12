from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import Website, WebsiteClassificationJob
from app.schemas.job_queue import (
    BatchJobRetryFailure,
    BatchJobRetryResponse,
    QueueJobsPageResponse,
)
from app.schemas.website import (
    WebsiteClassificationJobResponse,
    WebsiteReclassificationBatchResponse,
)
from app.services.websites.master_websites import get_master_crawls_by_ids
ACTIVE_JOB_STATUSES = ("queued", "running")


async def reclassify_saved_website(
    website_id: UUID,
    db: Session,
) -> WebsiteClassificationJobResponse:
    return await run_in_threadpool(
        _queue_saved_website_classification,
        website_id,
        db,
    )


def _queue_saved_website_classification(
    website_id: UUID,
    db: Session,
) -> WebsiteClassificationJobResponse:
    website = db.scalar(
        select(Website)
        .where(Website.id == website_id)
    )
    if website is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website not found.",
        )
    crawl = (
        get_master_crawls_by_ids([website.crawl_id]).get(website.crawl_id)
        if website.crawl_id is not None
        else None
    )
    if crawl is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This website has no saved crawl data to classify.",
        )
    if not crawl.get("object_key"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This website has no saved crawl document to classify.",
        )
    job = db.scalar(
        select(WebsiteClassificationJob).where(
            WebsiteClassificationJob.website_id == website.id,
            WebsiteClassificationJob.source_crawl_id == website.crawl_id,
            WebsiteClassificationJob.status.in_(ACTIVE_JOB_STATUSES),
        )
    )
    if job is None:
        job = WebsiteClassificationJob(
            website_id=website.id,
            source_crawl_id=website.crawl_id,
        )
        try:
            with db.begin_nested():
                db.add(job)
                db.flush()
        except IntegrityError:
            job = db.scalar(
                select(WebsiteClassificationJob).where(
                    WebsiteClassificationJob.website_id == website.id,
                    WebsiteClassificationJob.source_crawl_id
                    == website.crawl_id,
                    WebsiteClassificationJob.status.in_(ACTIVE_JOB_STATUSES),
                )
            )
            if job is None:
                raise
        db.commit()

    return _serialize_classification_job(job, website)


async def reclassify_unclassified_websites(
    db: Session,
) -> WebsiteReclassificationBatchResponse:
    return await run_in_threadpool(_queue_unclassified_classifications, db)


def _queue_unclassified_classifications(
    db: Session,
) -> WebsiteReclassificationBatchResponse:
    websites = db.scalars(
        select(Website)
        .where(Website.crawl_id.is_not(None))
    ).all()
    eligible = [
        website
        for website in websites
        if (
            not website.page_type
            or not website.site_topic
            or (
                website.content_rating is None
                and not website.content_classification_manual
            )
        )
    ]
    if not eligible:
        return WebsiteReclassificationBatchResponse(
            eligible_count=0,
            queued_count=0,
            already_queued_count=0,
            skipped_count=0,
        )

    crawls = get_master_crawls_by_ids(
        website.crawl_id for website in eligible if website.crawl_id is not None
    )
    eligible = [
        website for website in eligible if website.crawl_id in crawls
    ]
    active_jobs = db.scalars(
        select(WebsiteClassificationJob).where(
            WebsiteClassificationJob.website_id.in_(
                [website.id for website in eligible]
            ),
            WebsiteClassificationJob.source_crawl_id.in_(
                [website.crawl_id for website in eligible]
            ),
            WebsiteClassificationJob.status.in_(ACTIVE_JOB_STATUSES),
        )
    ).all()
    active_keys = {
        (job.website_id, job.source_crawl_id)
        for job in active_jobs
    }

    queued_count = 0
    already_queued_count = 0
    skipped_count = 0
    for website in eligible:
        key = (website.id, website.crawl_id)
        if key in active_keys:
            already_queued_count += 1
            continue
        job = WebsiteClassificationJob(
            website_id=website.id,
            source_crawl_id=website.crawl_id,
        )
        try:
            with db.begin_nested():
                db.add(job)
                db.flush()
        except IntegrityError:
            already_queued_count += 1
        else:
            queued_count += 1

    db.commit()
    return WebsiteReclassificationBatchResponse(
        eligible_count=len(eligible),
        queued_count=queued_count,
        already_queued_count=already_queued_count,
        skipped_count=skipped_count,
    )


def list_classification_jobs(
    db: Session,
    *,
    page: int = 1,
    page_size: int = 25,
    search: str = "",
    status_filter: str | None = None,
) -> QueueJobsPageResponse[WebsiteClassificationJobResponse]:
    search_filters = []
    if normalized_search := search.strip().lower():
        search_filters.append(
            or_(
                func.lower(Website.website_url).contains(normalized_search),
                func.lower(Website.domain).contains(normalized_search),
                func.lower(WebsiteClassificationJob.error).contains(
                    normalized_search,
                ),
            )
        )

    status_counts = dict(
        db.execute(
            select(WebsiteClassificationJob.status, func.count())
            .join(Website, Website.id == WebsiteClassificationJob.website_id)
            .where(*search_filters)
            .group_by(WebsiteClassificationJob.status)
        ).all()
    )
    filters = list(search_filters)
    if status_filter is not None:
        filters.append(WebsiteClassificationJob.status == status_filter)
    total_count = db.scalar(
        select(func.count(WebsiteClassificationJob.id))
        .join(Website, Website.id == WebsiteClassificationJob.website_id)
        .where(*filters)
    ) or 0
    rows = db.execute(
        select(WebsiteClassificationJob, Website)
        .join(Website, Website.id == WebsiteClassificationJob.website_id)
        .where(*filters)
        .order_by(
            WebsiteClassificationJob.created_at.desc(),
            WebsiteClassificationJob.id.desc(),
        )
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    return QueueJobsPageResponse(
        items=[
            _serialize_classification_job(job, website)
            for job, website in rows
        ],
        total_count=total_count,
        page=page,
        page_size=page_size,
        status_counts=status_counts,
    )


def get_classification_job(
    job_id: UUID,
    db: Session,
) -> WebsiteClassificationJobResponse:
    row = db.execute(
        select(WebsiteClassificationJob, Website)
        .join(Website, Website.id == WebsiteClassificationJob.website_id)
        .where(WebsiteClassificationJob.id == job_id)
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Classification job not found.",
        )
    job, website = row
    return _serialize_classification_job(job, website)


def retry_classification_job(
    job_id: UUID,
    db: Session,
) -> WebsiteClassificationJobResponse:
    job = db.scalar(
        select(WebsiteClassificationJob).where(
            WebsiteClassificationJob.id == job_id,
        )
    )
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Classification job not found.",
        )
    if job.status not in {"failed", "skipped"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only failed or skipped classification jobs can be retried.",
        )

    website = db.get(Website, job.website_id)
    if website is None or website.crawl_id is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This website no longer has saved crawl data to classify.",
        )
    if website.crawl_id != job.source_crawl_id:
        return _queue_saved_website_classification(website.id, db)

    active_job = db.scalar(
        select(WebsiteClassificationJob).where(
            WebsiteClassificationJob.website_id == job.website_id,
            WebsiteClassificationJob.source_crawl_id == job.source_crawl_id,
            WebsiteClassificationJob.status.in_(ACTIVE_JOB_STATUSES),
            WebsiteClassificationJob.id != job.id,
        )
    )
    if active_job is not None:
        return _serialize_classification_job(active_job, website)

    job.status = "queued"
    job.error = None
    job.started_at = None
    job.completed_at = None
    db.commit()
    return _serialize_classification_job(job, website)


def retry_failed_classification_jobs(
    job_ids: list[UUID],
    db: Session,
) -> BatchJobRetryResponse:
    retried_job_ids: list[UUID] = []
    failures: list[BatchJobRetryFailure] = []
    for job_id in dict.fromkeys(job_ids):
        try:
            retried_job = retry_classification_job(job_id, db)
            retried_job_ids.append(retried_job.id)
        except HTTPException as exc:
            db.rollback()
            detail = exc.detail if isinstance(exc.detail, str) else (
                "Could not retry this classification job."
            )
            failures.append(BatchJobRetryFailure(job_id=job_id, message=detail))
    return BatchJobRetryResponse(
        retried_job_ids=retried_job_ids,
        failures=failures,
    )


def _serialize_classification_job(
    job: WebsiteClassificationJob,
    website: Website,
) -> WebsiteClassificationJobResponse:
    return WebsiteClassificationJobResponse(
        id=job.id,
        website_id=website.id,
        website_url=website.website_url,
        domain=website.domain,
        status=job.status,
        attempts=job.attempts,
        error=job.error,
        created_at=job.created_at,
        updated_at=job.updated_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
    )
