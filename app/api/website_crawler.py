from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_db
from app.schemas.website_crawl import (
    WebsiteCrawlBatchExcludedResponse,
    WebsiteCrawlBatchJobResponse,
    WebsiteCrawlBatchRequest,
    WebsiteCrawlBatchResponse,
    WebsiteCrawlJobResponse,
    WebsiteCrawlRequest,
    ManualWebsiteCrawlCompletionRequest,
    ManualWebsiteCrawlCompletionResponse,
)
from app.schemas.job_queue import (
    BatchJobRetryRequest,
    BatchJobRetryResponse,
    JobQueueStatusSummary,
    QueueJobsPageResponse,
)
from app.services.crawl_jobs import (
    create_website_crawl_job,
    create_website_crawl_jobs,
    get_website_crawl_job,
    list_website_crawl_failure_reasons,
    list_website_crawl_jobs,
    retry_failed_website_crawl_jobs,
    retry_website_crawl_job,
    summarize_website_crawl_jobs,
)
from app.services.manual_website_completion import (
    complete_failed_website_crawl_manually,
)
from app.tenant_context import get_tenant_context


router = APIRouter(
    prefix="/crawler",
    tags=["Website Crawler"],
)


def _group_assignment_owner(
    group_id: UUID | None,
    new_group_name: str | None,
) -> tuple[UUID | None, UUID | None]:
    if group_id is None and new_group_name is None:
        return None, None
    context = get_tenant_context()
    if context is None or context.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to assign websites to a group.",
        )
    return context.organization_id, context.user_id


@router.post(
    "/crawl/batch",
    response_model=WebsiteCrawlBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def crawl_websites(
    payload: WebsiteCrawlBatchRequest,
    db: Annotated[Session, Depends(get_db)],
) -> WebsiteCrawlBatchResponse:
    organization_id, created_by_user_id = _group_assignment_owner(
        payload.group_id,
        payload.new_group_name,
    )
    jobs, excluded = await create_website_crawl_jobs(
        [str(website_url) for website_url in payload.website_urls],
        db,
        group_id=payload.group_id,
        new_group_name=payload.new_group_name,
        organization_id=organization_id,
        created_by_user_id=created_by_user_id,
    )
    return WebsiteCrawlBatchResponse(
        jobs=[
            WebsiteCrawlBatchJobResponse(
                id=job.id,
                website_url=job.website_url,
                status=job.status,
            )
            for job in jobs
        ],
        excluded=[
            WebsiteCrawlBatchExcludedResponse(
                website_url=item.website_url,
                reason=item.reason,
            )
            for item in excluded
        ],
    )


@router.post(
    "/crawl",
    response_model=WebsiteCrawlJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def crawl_website(
    payload: WebsiteCrawlRequest,
    db: Annotated[Session, Depends(get_db)],
) -> WebsiteCrawlJobResponse:
    organization_id, created_by_user_id = _group_assignment_owner(
        payload.group_id,
        payload.new_group_name,
    )
    job = await create_website_crawl_job(
        str(payload.website_url),
        db,
        group_id=payload.group_id,
        new_group_name=payload.new_group_name,
        organization_id=organization_id,
        created_by_user_id=created_by_user_id,
    )
    return await run_in_threadpool(get_website_crawl_job, job.id, db)


@router.get(
    "/jobs",
    response_model=QueueJobsPageResponse[WebsiteCrawlJobResponse],
)
def list_crawl_jobs(
    db: Annotated[Session, Depends(get_db)],
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: Annotated[str, Query(max_length=300)] = "",
    failure_reason: Annotated[str | None, Query(max_length=2000)] = None,
    status_filter: Literal[
        "queued",
        "running",
        "succeeded",
        "failed",
        "manual",
    ]
    | None = Query(default=None, alias="status"),
) -> QueueJobsPageResponse[WebsiteCrawlJobResponse]:
    return list_website_crawl_jobs(
        db,
        page=page,
        page_size=page_size,
        search=search,
        failure_reason=failure_reason,
        status=status_filter,
    )


@router.get("/jobs/failure-reasons", response_model=list[str])
def list_crawl_job_failure_reasons(
    db: Annotated[Session, Depends(get_db)],
) -> list[str]:
    return list_website_crawl_failure_reasons(db)


@router.get("/jobs/summary", response_model=JobQueueStatusSummary)
def website_crawl_job_summary(
    db: Annotated[Session, Depends(get_db)],
) -> JobQueueStatusSummary:
    return summarize_website_crawl_jobs(db)


@router.post(
    "/jobs/retry-batch",
    response_model=BatchJobRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_crawl_jobs_batch(
    payload: BatchJobRetryRequest,
    db: Annotated[Session, Depends(get_db)],
) -> BatchJobRetryResponse:
    return await retry_failed_website_crawl_jobs(payload.job_ids, db)


@router.post(
    "/jobs/{job_id}/retry",
    response_model=WebsiteCrawlJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_crawl_job(
    job_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> WebsiteCrawlJobResponse:
    return await retry_website_crawl_job(job_id, db)


@router.post(
    "/jobs/{job_id}/manual-completion",
    response_model=ManualWebsiteCrawlCompletionResponse,
)
async def complete_crawl_job_manually(
    job_id: UUID,
    payload: ManualWebsiteCrawlCompletionRequest,
    db: Annotated[Session, Depends(get_db)],
) -> ManualWebsiteCrawlCompletionResponse:
    return await complete_failed_website_crawl_manually(job_id, payload, db)


@router.get("/jobs/{job_id}", response_model=WebsiteCrawlJobResponse)
def get_crawl_job(
    job_id: UUID,
    db: Annotated[Session, Depends(get_db)],
) -> WebsiteCrawlJobResponse:
    return get_website_crawl_job(job_id, db)
