import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps import get_db, require_authenticated_context
from app.schemas.website_crawl import (
    WebsiteCrawlBatchExcludedResponse,
    WebsiteCrawlBatchImportRequest,
    WebsiteCrawlBatchImportResponse,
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
from app.services.crawl.crawl_jobs import (
    create_website_crawl_job,
    create_website_crawl_jobs,
    get_website_crawl_job,
    list_website_crawl_failure_reasons,
    list_website_crawl_jobs,
    retry_failed_website_crawl_jobs,
    retry_website_crawl_job,
    summarize_website_crawl_jobs,
)
from app.services.crawl.manual_website_completion import (
    complete_failed_website_crawl_manually,
)
from app.services.crawl.website_crawl_imports import (
    create_website_crawl_import,
    get_website_crawl_import,
)
from app.tenant_context import TenantContext, get_tenant_context


router = APIRouter(
    prefix="/crawler",
    tags=["Website Crawler"],
)
website_add_router = APIRouter(
    prefix="/websites",
    tags=["Websites"],
)

logger = logging.getLogger(__name__)


def _persistence_error(
    db: Session,
    action: str,
    exc: SQLAlchemyError | RuntimeError,
) -> HTTPException:
    db.rollback()
    logger.error(
        "Could not %s website crawl records.",
        action,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    if isinstance(exc, ProgrammingError) and action == "start website import":
        detail = (
            "Database schema/query error (ProgrammingError). Verify that the "
            "website_crawl_batch_imports table exists in the API's tenant "
            "database and that migrations are current; check API server logs "
            "for the underlying error."
        )
    else:
        detail = (
            f"Database operation failed ({type(exc).__name__}). "
            "Check the API server logs for details."
        )
    return HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail=detail,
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


@website_add_router.post(
    "/add-websites",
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
    try:
        jobs, excluded = await create_website_crawl_jobs(
            [str(website_url) for website_url in payload.website_urls],
            db,
            group_id=payload.group_id,
            new_group_name=payload.new_group_name,
            organization_id=organization_id,
            created_by_user_id=created_by_user_id,
            queue_hypestat=True,
            queue_ahrefs=True,
        )
    except (SQLAlchemyError, RuntimeError) as exc:
        raise _persistence_error(db, "queue websites", exc) from exc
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


@website_add_router.post(
    "/add-websites/imports",
    response_model=WebsiteCrawlBatchImportResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_website_crawl_import(
    payload: WebsiteCrawlBatchImportRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[
        TenantContext,
        Depends(require_authenticated_context),
    ],
) -> WebsiteCrawlBatchImportResponse:
    if context.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in to import websites.",
        )
    try:
        return await run_in_threadpool(
            create_website_crawl_import,
            db,
            [str(website_url) for website_url in payload.website_urls],
            organization_id=context.organization_id,
            created_by_user_id=context.user_id,
            group_id=payload.group_id,
            new_group_name=payload.new_group_name,
        )
    except (SQLAlchemyError, RuntimeError) as exc:
        raise _persistence_error(db, "start website import", exc) from exc


@website_add_router.get(
    "/add-websites/imports/{import_id}",
    response_model=WebsiteCrawlBatchImportResponse,
)
def website_crawl_import_status(
    import_id: UUID,
    db: Annotated[Session, Depends(get_db)],
    _context: Annotated[
        TenantContext,
        Depends(require_authenticated_context),
    ],
) -> WebsiteCrawlBatchImportResponse:
    return get_website_crawl_import(import_id, db)


@website_add_router.post(
    "/add-website",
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
        queue_hypestat=True,
        queue_ahrefs=True,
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
