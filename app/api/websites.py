import logging
from datetime import datetime, timezone
from decimal import Decimal
from functools import wraps
from time import perf_counter
from typing import Annotated, Callable, Literal, ParamSpec, TypeVar
from uuid import UUID

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    Response,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_db, require_authenticated_context
from app.models import (
    Contact,
    ServiceType,
    Website,
    WebsiteAnalyticsIndex,
    WebsiteCrawlJob,
    WebsiteGroup,
    WebsiteService,
)
from app.schemas.job_queue import BatchJobRetryRequest, BatchJobRetryResponse
from app.schemas.job_queue import QueueJobsPageResponse
from app.schemas.content import ContentTag
from app.schemas.pagespeed import PageSpeedScanSummary
from app.schemas.website import (
    WebsiteCorpusAnalysisResponse,
    WebsiteCorpusWordsResponse,
    WebsiteCorpusAnalysisJobResponse,
    WebsiteCrawlJobHistoryResponse,
    WebsiteContactCreate,
    WebsiteContactResponse,
    WebsiteContactUpdate,
    WebsiteGroupCreate,
    WebsiteGroupMembershipResponse,
    WebsiteGroupMembershipUpdate,
    WebsiteGroupResponse,
    WebsiteGroupUpdate,
    WebsiteDetailResponse,
    WebsiteDiscoveryKeywordResponse,
    WebsiteHypeStatProfileResponse,
    WebsiteHypeStatFetchJobResponse,
    WebsiteAhrefsMetricsResponse,
    WebsiteNotesResponse,
    WebsiteNotesUpdate,
    WebsiteBulkEnrichmentResponse,
    WebsiteBatchStatusUpdateRequest,
    WebsiteBatchStatusUpdateResponse,
    WebsiteClassificationJobResponse,
    WebsiteEnrichmentCountsResponse,
    WebsiteReclassificationBatchResponse,
    WebsiteRegistryFacetsResponse,
    WebsiteRegistryPageResponse,
    WebsiteRegistryStatsResponse,
    WebsiteResponse,
    WebsiteServiceResponse,
    WebsiteServicesReplace,
    WebsiteUpdate,
)
from app.schemas.website_analytics import (
    WebsiteAnalyticsPendingResponse,
    WebsiteAnalyticsResponse,
)
from app.schemas.website_crawl import (
    CrawlPageClassification,
    WebsiteCrawlResponse,
)
from app.services.websites.website_corpus_words import (
    get_website_corpus_words_and_queue,
)
from app.services.websites.website_corpus_jobs import (
    enqueue_website_corpus_analysis_jobs,
    list_website_corpus_analysis_jobs,
    retry_failed_website_corpus_analysis_jobs,
    retry_website_corpus_analysis_job,
)
from app.services.websites.website_hypestat_jobs import (
    list_hypestat_fetch_jobs,
    queue_missing_website_hypestat_profiles,
    retry_failed_hypestat_fetch_jobs,
    retry_hypestat_fetch_job,
)
from app.services.websites.website_ahrefs_jobs import (
    queue_missing_website_ahrefs_domain_ratings,
)
from app.services.integrations.pagespeed_jobs import queue_missing_website_pagespeed_scans
from app.services.websites.website_classification import (
    get_classification_job,
    list_classification_jobs,
    reclassify_saved_website,
    reclassify_unclassified_websites,
    retry_classification_job,
    retry_failed_classification_jobs,
)
from app.services.websites.website_enrichment_counts import (
    get_website_enrichment_counts,
)
from app.services.normalization import extract_tld, normalize_domain
from app.services.websites.website_registry import (
    canonical_website_url,
    update_websites_status,
)
from app.services.integrations.ahrefs import (
    fetch_website_ahrefs_metrics,
)
from app.services.websites.website_hypestat import refetch_website_hypestat_profile
from app.services.websites.website_registry_query import (
    WebsiteSortKey,
    get_latest_outreach_sender_emails,
    get_website_registry_facets,
    get_website_registry_page,
    get_website_registry_stats,
)
from app.services.websites.website_analytics_snapshots import (
    get_website_analytics_snapshot,
)
from app.services.websites.master_websites import (
    ensure_master_website_link,
    get_master_analytics_by_ids,
    get_master_crawls_by_ids,
    get_master_registry_analytics_by_ids,
    get_or_create_master_website,
    update_master_website_analytics,
)
from app.services.crawl.crawl_storage import load_crawl_document
from app.tenant_context import TenantContext


router = APIRouter(prefix="/websites", tags=["Websites"])
logger = logging.getLogger(__name__)
P = ParamSpec("P")
R = TypeVar("R")

WebsiteSession = Annotated[Session, Depends(get_db)]
CurrentContext = Annotated[
    TenantContext,
    Depends(require_authenticated_context),
]
PAGESPEED_HISTORY_LIMIT = 10


def _log_registry_page_errors(
    endpoint: Callable[P, R],
) -> Callable[P, R]:
    @wraps(endpoint)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        started_at = perf_counter()
        logger.info("GET /api/v1/websites/registry-page started")
        try:
            response = endpoint(*args, **kwargs)
        except Exception:
            logger.exception(
                "GET /api/v1/websites/registry-page failed",
            )
            raise
        logger.info(
            "GET /api/v1/websites/registry-page handler completed in %.3f s",
            perf_counter() - started_at,
        )
        return response

    return wrapped


@router.get(
    "/analytics",
    response_model=WebsiteAnalyticsResponse | WebsiteAnalyticsPendingResponse,
    responses={
        status.HTTP_202_ACCEPTED: {
            "model": WebsiteAnalyticsPendingResponse,
            "description": "Analytics snapshot is being calculated.",
        },
    },
)
def read_website_analytics(
    context: CurrentContext,
    db: WebsiteSession,
    response: Response,
) -> WebsiteAnalyticsResponse | WebsiteAnalyticsPendingResponse:
    result = get_website_analytics_snapshot(db, context.organization_id)
    if isinstance(result, WebsiteAnalyticsPendingResponse):
        response.status_code = status.HTTP_202_ACCEPTED
        response.headers["Retry-After"] = str(result.retry_after_seconds)
    return result


@router.get(
    "/enrichment-counts",
    response_model=WebsiteEnrichmentCountsResponse,
)
def website_enrichment_counts(
    db: WebsiteSession,
) -> WebsiteEnrichmentCountsResponse:
    return get_website_enrichment_counts(db)


@router.get("", response_model=list[WebsiteResponse])
def list_websites(
    context: CurrentContext,
    db: WebsiteSession,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    page_type: str | None = Query(default=None, max_length=64),
    search: Annotated[str, Query(max_length=300)] = "",
) -> list[WebsiteResponse]:
    statement = (
        select(Website)
        .options(
            selectinload(Website.contacts).load_only(
                Contact.business_email,
                Contact.business_phone,
            ),
            selectinload(Website.services).selectinload(
                WebsiteService.service_type,
            ),
        )
        .order_by(Website.created_at.desc(), Website.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if page_type is not None:
        statement = statement.where(Website.page_type == page_type)
    if search:
        statement = statement.where(
            Website.website_url.contains(search, autoescape=True)
            | Website.domain.contains(search, autoescape=True)
        )

    websites = list(db.scalars(statement).all())
    crawl_job_statuses = (
        _crawl_job_statuses(db, websites)
        if context.is_platform_admin
        else {}
    )
    master_analytics = get_master_registry_analytics_by_ids(
        website.master_website_id
        for website in websites
        if website.master_website_id is not None
    )
    return [
        _website_response(
            website,
            crawl_job_statuses.get(website.website_url),
            include_job_status=context.is_platform_admin,
            master_analytics_data=master_analytics.get(
                website.master_website_id,
                {},
            )
            if website.master_website_id is not None
            else {},
        )
        for website in websites
    ]


@router.get("/service-types", response_model=list[str])
def list_website_service_types(
    context: CurrentContext,
    db: WebsiteSession,
) -> list[str]:
    return list(
        db.scalars(
            select(ServiceType.name)
            .join(
                WebsiteService,
                WebsiteService.service_type_id == ServiceType.id,
            )
            .join(Website, Website.id == WebsiteService.website_id)
            .where(Website.organization_id == context.organization_id)
            .group_by(ServiceType.name)
            .order_by(func.lower(ServiceType.name), ServiceType.name)
        ).all()
    )


@router.get("/groups", response_model=list[WebsiteGroupResponse])
def list_website_groups(
    context: CurrentContext,
    db: WebsiteSession,
) -> list[WebsiteGroupResponse]:
    groups = db.scalars(
        select(WebsiteGroup)
        .options(selectinload(WebsiteGroup.websites))
        .where(WebsiteGroup.organization_id == context.organization_id)
        .order_by(WebsiteGroup.created_at.desc(), WebsiteGroup.id.desc())
    ).all()
    return [
        WebsiteGroupResponse(
            id=group.id,
            name=group.name,
            created_at=group.created_at,
            website_count=len(group.websites),
        )
        for group in groups
    ]


@router.post(
    "/groups",
    response_model=WebsiteGroupResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_website_group(
    payload: WebsiteGroupCreate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteGroupResponse:
    websites = _websites_for_context(db, payload.website_ids, context)
    group = WebsiteGroup(
        organization_id=context.organization_id,
        created_by_user_id=context.user_id,
        name=payload.name,
        websites=websites,
    )
    db.add(group)
    db.commit()
    db.refresh(group)
    return WebsiteGroupResponse(
        id=group.id,
        name=group.name,
        created_at=group.created_at,
        website_count=len(websites),
    )


@router.patch(
    "/groups/{group_id}",
    response_model=WebsiteGroupResponse,
)
def update_website_group(
    group_id: UUID,
    payload: WebsiteGroupUpdate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteGroupResponse:
    group = _website_group_for_context(db, group_id, context)
    group.name = payload.name
    db.commit()
    db.refresh(group)
    return WebsiteGroupResponse(
        id=group.id,
        name=group.name,
        created_at=group.created_at,
        website_count=len(group.websites),
    )


@router.delete(
    "/groups/{group_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_website_group(
    group_id: UUID,
    context: CurrentContext,
    db: WebsiteSession,
) -> None:
    group = _website_group_for_context(db, group_id, context)
    db.delete(group)
    db.commit()


@router.post(
    "/groups/members",
    response_model=WebsiteGroupMembershipResponse,
)
def update_website_group_members(
    payload: WebsiteGroupMembershipUpdate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteGroupMembershipResponse:
    websites = _websites_for_context(db, payload.website_ids, context)
    groups = db.scalars(
        select(WebsiteGroup)
        .options(selectinload(WebsiteGroup.websites))
        .where(WebsiteGroup.organization_id == context.organization_id)
    ).all()
    target_group = (
        next((group for group in groups if group.id == payload.group_id), None)
        if payload.group_id is not None
        else None
    )
    if payload.action in ("add", "move") and target_group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website group not found.",
        )

    updated_count = 0
    for website in websites:
        existing_groups = [
            group for group in groups if website in group.websites
        ]
        if payload.action == "ungroup":
            for group in existing_groups:
                group.websites.remove(website)
                updated_count += 1
            continue
        if payload.action == "move":
            for group in existing_groups:
                if group.id != payload.group_id:
                    group.websites.remove(website)
                    updated_count += 1
        if target_group is not None and website not in target_group.websites:
            target_group.websites.append(website)
            updated_count += 1

    db.commit()
    return WebsiteGroupMembershipResponse(updated_count=updated_count)


@router.get("/registry-page", response_model=WebsiteRegistryPageResponse)
@_log_registry_page_errors
def list_website_registry_page(
    context: CurrentContext,
    db: WebsiteSession,
    background_tasks: BackgroundTasks,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    cursor: Annotated[str | None, Query(max_length=500)] = None,
    include_counts: bool = Query(default=True),
    search: Annotated[str, Query(max_length=300)] = "",
    status_filter: Literal[
        "new",
        "checked",
        "qualified",
        "contacted",
        "converted",
        "disqualified",
        "needs_review",
    ]
    | None = Query(default=None, alias="status"),
    page_type: str | None = Query(default=None, max_length=64),
    content_rating: Literal[
        "ALL_AGES",
        "13_PLUS",
        "18_PLUS",
        "UNKNOWN",
    ]
    | None = Query(default=None),
    content_tags: Annotated[list[ContentTag] | None, Query(max_length=100)] = None,
    category: str | None = Query(default=None, max_length=100),
    language: str | None = Query(default=None, max_length=35),
    discovery_source: str | None = Query(default=None, max_length=255),
    tld_domain: Annotated[str, Query(max_length=63)] = "",
    minimum_monthly_visits: float | None = Query(default=None, ge=0),
    minimum_referring_domains: float | None = Query(default=None, ge=0),
    maximum_global_rank: float | None = Query(default=None, ge=1),
    pagespeed_strategy: Literal["desktop", "mobile"] | None = Query(
        default=None,
    ),
    pagespeed_category: Literal[
        "performance",
        "accessibility",
        "best-practices",
        "seo",
    ]
    | None = Query(default=None),
    minimum_pagespeed_score: int | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    maximum_pagespeed_score: int | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    minimum_ahrefs_domain_rating: float | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    maximum_ahrefs_domain_rating: float | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    hypestat_country: str | None = Query(default=None, max_length=100),
    backlink_country: str | None = Query(default=None, max_length=100),
    audience_country: str | None = Query(default=None, max_length=100),
    group_id: UUID | None = Query(default=None),
    service_type: Annotated[str, Query(max_length=100)] = "",
    service_direction: Literal["offers", "seeks"] | None = Query(
        default=None,
    ),
    service_currency: Annotated[
        str,
        Query(min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$"),
    ]
    | None = None,
    minimum_service_price: Decimal | None = Query(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    ),
    maximum_service_price: Decimal | None = Query(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    ),
    sort_by: WebsiteSortKey | None = Query(default=None),
    sort_direction: Literal["ascending", "descending"] = "ascending",
) -> WebsiteRegistryPageResponse:
    if cursor is not None and (
        search
        or sort_by is not None
        or any(
            value is not None
            for value in (
                status_filter,
                page_type,
                content_rating,
                *(content_tags or []),
                category,
                language,
                discovery_source,
                tld_domain or None,
                minimum_monthly_visits,
                minimum_referring_domains,
                maximum_global_rank,
                pagespeed_strategy,
                pagespeed_category,
                minimum_pagespeed_score,
                maximum_pagespeed_score,
                minimum_ahrefs_domain_rating,
                maximum_ahrefs_domain_rating,
                hypestat_country,
                backlink_country,
                audience_country,
                group_id,
                service_type or None,
                service_direction,
                service_currency,
                minimum_service_price,
                maximum_service_price,
            )
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cursor pagination supports the default registry ordering only.",
        )
    if (
        minimum_pagespeed_score is not None
        or maximum_pagespeed_score is not None
    ) and (pagespeed_strategy is None or pagespeed_category is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=(
                "Choose a PageSpeed device and category when filtering scores."
            ),
        )
    if (
        minimum_pagespeed_score is not None
        and maximum_pagespeed_score is not None
        and minimum_pagespeed_score > maximum_pagespeed_score
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Minimum PageSpeed score cannot exceed the maximum.",
        )
    if (
        minimum_service_price is not None
        or maximum_service_price is not None
    ) and service_currency is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose a currency when filtering by service price.",
        )
    if (
        minimum_service_price is not None
        and maximum_service_price is not None
        and minimum_service_price > maximum_service_price
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Minimum service price cannot exceed the maximum.",
        )
    registry_query_started_at = perf_counter()
    logger.info("Registry page: querying tenant website registry")
    try:
        (
            websites,
            total_count,
            has_more,
            indexed_count,
            website_count,
            next_cursor,
        ) = (
        get_website_registry_page(
            db,
            limit=limit,
            offset=offset,
            cursor=cursor,
            search=search,
            group_id=group_id,
            status=status_filter,
            page_type=page_type,
            content_rating=content_rating,
            content_tags=content_tags or [],
            category=category,
            language=language,
            discovery_source=discovery_source,
            tld_domain=tld_domain,
            minimum_monthly_visits=minimum_monthly_visits,
            minimum_referring_domains=minimum_referring_domains,
            maximum_global_rank=maximum_global_rank,
            pagespeed_strategy=pagespeed_strategy,
            pagespeed_category=pagespeed_category,
            minimum_pagespeed_score=minimum_pagespeed_score,
            maximum_pagespeed_score=maximum_pagespeed_score,
            minimum_ahrefs_domain_rating=minimum_ahrefs_domain_rating,
            maximum_ahrefs_domain_rating=maximum_ahrefs_domain_rating,
            hypestat_country=hypestat_country,
            backlink_country=backlink_country,
            audience_country=audience_country,
            service_type=service_type,
            service_direction=service_direction,
            service_currency=service_currency,
            minimum_service_price=minimum_service_price,
            maximum_service_price=maximum_service_price,
            sort_by=sort_by,
            sort_direction=sort_direction,
            include_counts=include_counts,
        )
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    logger.info(
        "Registry page: loaded %s websites in %.3f s",
        len(websites),
        perf_counter() - registry_query_started_at,
    )
    crawl_job_statuses = (
        _crawl_job_statuses(db, websites)
        if context.is_platform_admin
        else {}
    )
    corpus_response, corpus_job_ids = get_website_corpus_words_and_queue(
        db,
        [website.id for website in websites],
    )
    if corpus_job_ids:
        background_tasks.add_task(
            enqueue_website_corpus_analysis_jobs,
            corpus_job_ids,
        )
    corpus_by_website = {
        analysis.website_id: analysis
        for analysis in corpus_response.websites
    }
    pending_corpus_ids = set(corpus_response.pending_website_ids)
    failed_corpus_ids = set(corpus_response.failed_website_ids)
    analytics_indexes = {
        index.website_id: index
        for index in db.scalars(
            select(WebsiteAnalyticsIndex).where(
                WebsiteAnalyticsIndex.website_id.in_(
                    [website.id for website in websites]
                )
            )
        )
    }
    outreach_senders = get_latest_outreach_sender_emails(db, websites)
    master_website_ids = [
        website.master_website_id
        for website in websites
        if website.master_website_id is not None
    ]
    master_query_started_at = perf_counter()
    logger.info(
        "Registry page: loading shared analytics for %s websites",
        len(master_website_ids),
    )
    master_analytics = get_master_registry_analytics_by_ids(master_website_ids)
    logger.info(
        "Registry page: loaded shared analytics in %.3f s",
        perf_counter() - master_query_started_at,
    )
    return WebsiteRegistryPageResponse(
        items=[
            _website_response(
                website,
                crawl_job_statuses.get(website.website_url),
                include_job_status=context.is_platform_admin,
                include_created_by=False,
                outreach_from_email=outreach_senders.get(website.id),
                master_analytics_data=master_analytics.get(
                    website.master_website_id,
                    {},
                )
                if website.master_website_id is not None
                else {},
                corpus_analysis=corpus_by_website.get(website.id),
                corpus_index=analytics_indexes.get(website.id),
                corpus_status=(
                    "ready"
                    if website.id in corpus_by_website
                    or (
                        website.id in analytics_indexes
                        and _current_index_corpus(
                            analytics_indexes[website.id],
                        )
                    )
                    else "failed"
                    if website.id in failed_corpus_ids
                    else "pending"
                    if website.id in pending_corpus_ids
                    else "unavailable"
                ),
            )
            for website in websites
        ],
        total_count=total_count,
        has_more=has_more,
        next_cursor=next_cursor,
        indexed_count=indexed_count,
        website_count=website_count,
    )


@router.get(
    "/registry-facets",
    response_model=WebsiteRegistryFacetsResponse,
)
def list_website_registry_facets(
    db: WebsiteSession,
) -> WebsiteRegistryFacetsResponse:
    return WebsiteRegistryFacetsResponse(**get_website_registry_facets(db))


@router.get(
    "/registry-stats",
    response_model=WebsiteRegistryStatsResponse,
)
def list_website_registry_stats(
    db: WebsiteSession,
) -> WebsiteRegistryStatsResponse:
    website_count, indexed_count = get_website_registry_stats(db)
    return WebsiteRegistryStatsResponse(
        indexed_count=indexed_count,
        website_count=website_count,
    )


@router.get("/corpus-words", response_model=WebsiteCorpusWordsResponse)
def website_corpus_words(
    background_tasks: BackgroundTasks,
    db: WebsiteSession,
    website_ids: list[UUID] | None = Query(default=None, max_length=100),
) -> WebsiteCorpusWordsResponse:
    response, job_ids = get_website_corpus_words_and_queue(
        db,
        website_ids=website_ids,
    )
    if job_ids:
        background_tasks.add_task(enqueue_website_corpus_analysis_jobs, job_ids)
    return response


@router.get(
    "/corpus-words/jobs",
    response_model=QueueJobsPageResponse[WebsiteCorpusAnalysisJobResponse],
)
def website_corpus_analysis_jobs(
    db: WebsiteSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: Annotated[str, Query(max_length=300)] = "",
    status_filter: Literal[
        "queued",
        "running",
        "succeeded",
        "failed",
        "skipped",
    ]
    | None = Query(default=None, alias="status"),
) -> QueueJobsPageResponse[WebsiteCorpusAnalysisJobResponse]:
    return list_website_corpus_analysis_jobs(
        db,
        page=page,
        page_size=page_size,
        search=search,
        status=status_filter,
    )


@router.post(
    "/corpus-words/jobs/retry-batch",
    response_model=BatchJobRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_website_corpus_analysis_batch(
    payload: BatchJobRetryRequest,
    db: WebsiteSession,
) -> BatchJobRetryResponse:
    return await retry_failed_website_corpus_analysis_jobs(
        payload.job_ids,
        db,
    )


@router.post(
    "/corpus-words/jobs/{job_id}/retry",
    response_model=WebsiteCorpusAnalysisJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_website_corpus_analysis(
    job_id: UUID,
    db: WebsiteSession,
) -> WebsiteCorpusAnalysisJobResponse:
    return await retry_website_corpus_analysis_job(job_id, db)


@router.patch(
    "/batch-status",
    response_model=WebsiteBatchStatusUpdateResponse,
)
def batch_update_status(
    payload: WebsiteBatchStatusUpdateRequest,
    db: WebsiteSession,
) -> WebsiteBatchStatusUpdateResponse:
    updated_count, not_found_count = update_websites_status(
        db,
        payload.website_ids,
        payload.status,
    )
    db.commit()
    return WebsiteBatchStatusUpdateResponse(
        requested_count=len(set(payload.website_ids)),
        updated_count=updated_count,
        not_found_count=not_found_count,
    )


@router.post(
    "/reclassify-unclassified",
    response_model=WebsiteReclassificationBatchResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reclassify_unclassified(
    db: WebsiteSession,
) -> WebsiteReclassificationBatchResponse:
    return await reclassify_unclassified_websites(db)


@router.get(
    "/classification-jobs",
    response_model=QueueJobsPageResponse[WebsiteClassificationJobResponse],
)
def classification_jobs(
    db: WebsiteSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: Annotated[str, Query(max_length=300)] = "",
    status_filter: Literal[
        "queued",
        "running",
        "succeeded",
        "failed",
        "skipped",
    ]
    | None = Query(default=None, alias="status"),
) -> QueueJobsPageResponse[WebsiteClassificationJobResponse]:
    return list_classification_jobs(
        db,
        page=page,
        page_size=page_size,
        search=search,
        status_filter=status_filter,
    )


@router.post(
    "/classification-jobs/retry-batch",
    response_model=BatchJobRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_classification_jobs(
    payload: BatchJobRetryRequest,
    db: WebsiteSession,
) -> BatchJobRetryResponse:
    return retry_failed_classification_jobs(payload.job_ids, db)


@router.get(
    "/classification-jobs/{job_id}",
    response_model=WebsiteClassificationJobResponse,
)
def classification_job(
    job_id: UUID,
    db: WebsiteSession,
) -> WebsiteClassificationJobResponse:
    return get_classification_job(job_id, db)


@router.post(
    "/classification-jobs/{job_id}/retry",
    response_model=WebsiteClassificationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_classification_job_route(
    job_id: UUID,
    db: WebsiteSession,
) -> WebsiteClassificationJobResponse:
    return retry_classification_job(job_id, db)


@router.post(
    "/ahrefs-domain-rating/fetch-missing",
    response_model=WebsiteBulkEnrichmentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def fetch_missing_ahrefs_domain_ratings(
    db: WebsiteSession,
) -> WebsiteBulkEnrichmentResponse:
    return await queue_missing_website_ahrefs_domain_ratings(db)


@router.post(
    "/hypestat/fetch-missing",
    response_model=WebsiteBulkEnrichmentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def fetch_missing_hypestat_profiles(
    db: WebsiteSession,
) -> WebsiteBulkEnrichmentResponse:
    return await queue_missing_website_hypestat_profiles(db)


@router.get(
    "/hypestat/jobs",
    response_model=QueueJobsPageResponse[WebsiteHypeStatFetchJobResponse],
)
def hypestat_profile_jobs(
    db: WebsiteSession,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    search: Annotated[str, Query(max_length=300)] = "",
    status_filter: Literal[
        "queued",
        "running",
        "succeeded",
        "failed",
        "skipped",
    ]
    | None = Query(default=None, alias="status"),
) -> QueueJobsPageResponse[WebsiteHypeStatFetchJobResponse]:
    return list_hypestat_fetch_jobs(
        db,
        page=page,
        page_size=page_size,
        search=search,
        status=status_filter,
    )


@router.post(
    "/hypestat/jobs/retry-batch",
    response_model=BatchJobRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_hypestat_profile_jobs(
    payload: BatchJobRetryRequest,
    db: WebsiteSession,
) -> BatchJobRetryResponse:
    return await retry_failed_hypestat_fetch_jobs(payload.job_ids, db)


@router.post(
    "/hypestat/jobs/{job_id}/retry",
    response_model=WebsiteHypeStatFetchJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_hypestat_profile_job(
    job_id: UUID,
    db: WebsiteSession,
) -> WebsiteHypeStatFetchJobResponse:
    return await retry_hypestat_fetch_job(job_id, db)


@router.post(
    "/pagespeed/fetch-missing",
    response_model=WebsiteBulkEnrichmentResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def fetch_missing_pagespeed_scans(
    db: WebsiteSession,
) -> WebsiteBulkEnrichmentResponse:
    return await queue_missing_website_pagespeed_scans(db)


@router.post(
    "/{website_id}/reclassify",
    response_model=WebsiteClassificationJobResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def reclassify_website(
    website_id: UUID,
    db: WebsiteSession,
) -> WebsiteClassificationJobResponse:
    return await reclassify_saved_website(website_id, db)


@router.get("/{website_id}", response_model=WebsiteDetailResponse)
def get_website_detail(
    website_id: UUID,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteDetailResponse:
    website = db.scalar(
        select(Website)
        .options(
            selectinload(Website.search_keywords),
            selectinload(Website.contacts),
            selectinload(Website.services).selectinload(
                WebsiteService.service_type,
            ),
        )
        .where(Website.id == website_id)
    )
    if website is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website not found.",
        )

    master_analytics = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    master_data = (
        master_analytics.get(website.master_website_id, {})
        if website.master_website_id is not None
        else {}
    )
    crawl_jobs = (
        db.scalars(
            select(WebsiteCrawlJob)
            .where(WebsiteCrawlJob.website_url == website.website_url)
            .order_by(
                WebsiteCrawlJob.created_at.desc(),
                WebsiteCrawlJob.id.desc(),
            )
        ).all()
        if context.is_platform_admin
        else []
    )
    shared_pagespeed_scans = []
    master_scan_data = master_data.get("pagespeed_scans")
    if isinstance(master_scan_data, dict):
        for scan in master_scan_data.values():
            if not isinstance(scan, dict):
                continue
            strategy = scan.get("strategy")
            if strategy not in ("desktop", "mobile"):
                continue
            summary = _master_pagespeed_summary(scan, strategy)
            if summary is not None:
                shared_pagespeed_scans.append(summary)
    shared_pagespeed_scans.sort(
        key=lambda scan: (scan.scanned_at, scan.id),
        reverse=True,
    )
    hypestat_profile = None
    if isinstance(master_data.get("hypestat"), dict):
        hypestat_profile = WebsiteHypeStatProfileResponse.model_validate(
            master_data["hypestat"]
        )
    shared_ahrefs_metrics = master_data.get("ahrefs_metrics")
    ahrefs_metrics = None
    if isinstance(shared_ahrefs_metrics, dict) and shared_ahrefs_metrics:
        latest_shared_ahrefs = max(
            shared_ahrefs_metrics.values(),
            key=lambda metric: str(metric.get("fetched_at", "")),
        )
        latest_shared_ahrefs = {
            **latest_shared_ahrefs,
            "domain_rating_license_url": (
                latest_shared_ahrefs.get("domain_rating_license_url")
                or latest_shared_ahrefs.get("license_url")
            ),
        }
        ahrefs_metrics = WebsiteAhrefsMetricsResponse.model_validate(
            latest_shared_ahrefs
        )
    crawl_job_status = (
        crawl_jobs[0].status
        if context.is_platform_admin and crawl_jobs
        else None
    )
    latest_crawl = master_data.get("latest_crawl")
    if not isinstance(latest_crawl, dict):
        latest_crawl = {}
    crawl_object_key = latest_crawl.get("object_key")
    crawl_metadata = latest_crawl
    if not isinstance(crawl_object_key, str) and website.crawl_id is not None:
        crawl_metadata = get_master_crawls_by_ids([website.crawl_id]).get(
            website.crawl_id,
            {},
        )
        crawl_object_key = crawl_metadata.get("object_key")
    crawl_document = (
        load_crawl_document(crawl_object_key)
        if isinstance(crawl_object_key, str)
        else None
    )
    master_site_type = master_data.get("category")
    if not isinstance(master_site_type, str):
        master_site_type = website.category
    shared_crawl_response = _master_crawl_response(
        crawl_metadata,
        crawl_document,
        master_site_type,
    )
    return WebsiteDetailResponse(
        website=_website_response(
            website,
            crawl_job_status,
            include_job_status=context.is_platform_admin,
            crawl_signals=_crawl_signals(crawl_document),
            master_analytics_data=master_analytics.get(
                website.master_website_id,
                {},
            )
            if website.master_website_id is not None
            else {},
        ),
        master_analytics_data=master_data,
        notes=website.notes,
        contacts=[
            WebsiteContactResponse.model_validate(contact)
            for contact in website.contacts
        ],
        crawl=shared_crawl_response,
        pagespeed_scans=[
            (
                scan
                if isinstance(scan, PageSpeedScanSummary)
                else PageSpeedScanSummary.model_validate(scan)
            )
            for scan in shared_pagespeed_scans[:PAGESPEED_HISTORY_LIMIT]
        ],
        hypestat_profile=(
            WebsiteHypeStatProfileResponse.model_validate(
                hypestat_profile
            )
            if hypestat_profile is not None
            else None
        ),
        ahrefs_metrics=(
            WebsiteAhrefsMetricsResponse.model_validate(ahrefs_metrics)
            if ahrefs_metrics is not None
            else None
        ),
        crawl_jobs=[
            WebsiteCrawlJobHistoryResponse.model_validate(job)
            for job in crawl_jobs
        ],
        discovery_keywords=[
            WebsiteDiscoveryKeywordResponse.model_validate(keyword)
            for keyword in website.search_keywords
        ],
    )


@router.patch(
    "/{website_id}/notes",
    response_model=WebsiteNotesResponse,
)
def update_website_notes(
    website_id: UUID,
    payload: WebsiteNotesUpdate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteNotesResponse:
    website = _get_website_for_context(db, website_id, context)
    website.notes = payload.notes
    db.commit()
    db.refresh(website)
    return WebsiteNotesResponse(notes=website.notes)


@router.get(
    "/{website_id}/contacts",
    response_model=list[WebsiteContactResponse],
)
def list_website_contacts(
    website_id: UUID,
    context: CurrentContext,
    db: WebsiteSession,
) -> list[WebsiteContactResponse]:
    website = _get_website_for_context(db, website_id, context)
    contacts = db.scalars(
        select(Contact)
        .where(
            Contact.website_id == website.id,
            Contact.organization_id == context.organization_id,
        )
        .order_by(Contact.name, Contact.id)
    ).all()
    return [WebsiteContactResponse.model_validate(contact) for contact in contacts]


@router.post(
    "/{website_id}/contacts",
    response_model=WebsiteContactResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_website_contact(
    website_id: UUID,
    payload: WebsiteContactCreate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteContactResponse:
    website = _get_website_for_context(db, website_id, context)
    contact = Contact(
        organization_id=website.organization_id,
        created_by_user_id=context.user_id,
        website_id=website.id,
        **payload.model_dump(),
    )
    db.add(contact)
    db.commit()
    db.refresh(contact)
    return WebsiteContactResponse.model_validate(contact)


@router.patch(
    "/{website_id}/contacts/{contact_id}",
    response_model=WebsiteContactResponse,
)
def update_website_contact(
    website_id: UUID,
    contact_id: UUID,
    payload: WebsiteContactUpdate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteContactResponse:
    website = _get_website_for_context(db, website_id, context)
    contact = db.scalar(
        select(Contact).where(
            Contact.id == contact_id,
            Contact.website_id == website.id,
            Contact.organization_id == context.organization_id,
        )
    )
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Contact not found for this website.",
        )
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(contact, field, value)
    db.commit()
    db.refresh(contact)
    return WebsiteContactResponse.model_validate(contact)


@router.delete(
    "/{website_id}/contacts/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_website_contact(
    website_id: UUID,
    contact_id: UUID,
    context: CurrentContext,
    db: WebsiteSession,
) -> None:
    website = _get_website_for_context(db, website_id, context)
    contact = db.scalar(
        select(Contact).where(
            Contact.id == contact_id,
            Contact.website_id == website.id,
            Contact.organization_id == context.organization_id,
        )
    )
    if contact is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Contact not found for this website.",
        )
    db.delete(contact)
    db.commit()


@router.get(
    "/{website_id}/pagespeed-scans/{scan_id}",
    response_model=PageSpeedScanSummary,
)
def get_website_pagespeed_scan(
    website_id: UUID,
    scan_id: UUID,
    db: WebsiteSession,
) -> PageSpeedScanSummary:
    website = db.get(Website, website_id)
    if website is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website not found.",
        )

    master_data = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    master_website_data = master_data.get(website.master_website_id, {})
    master_scans = master_website_data.get("pagespeed_scans")
    if isinstance(master_scans, dict):
        master_scan = master_scans.get(str(scan_id))
        if isinstance(master_scan, dict):
            strategy = master_scan.get("strategy")
            if strategy in ("desktop", "mobile"):
                summary = _master_pagespeed_summary(master_scan, strategy)
                if summary is not None:
                    return summary
    raise HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="PageSpeed scan not found.",
    )


@router.post(
    "/{website_id}/hypestat/refetch",
    response_model=WebsiteHypeStatProfileResponse,
)
async def refetch_hypestat_profile(
    website_id: UUID,
    db: WebsiteSession,
) -> WebsiteHypeStatProfileResponse:
    profile = await refetch_website_hypestat_profile(website_id, db)
    return WebsiteHypeStatProfileResponse.model_validate(profile)


@router.post(
    "/{website_id}/ahrefs-metrics",
    response_model=WebsiteAhrefsMetricsResponse,
    response_model_exclude_none=True,
)
async def refresh_ahrefs_metrics(
    website_id: UUID,
    db: WebsiteSession,
) -> WebsiteAhrefsMetricsResponse:
    return await fetch_website_ahrefs_metrics(website_id, db)


@router.put(
    "/{website_id}/services",
    response_model=list[WebsiteServiceResponse],
)
def replace_website_services(
    website_id: UUID,
    payload: WebsiteServicesReplace,
    context: CurrentContext,
    db: WebsiteSession,
) -> list[WebsiteServiceResponse]:
    website = _get_website_for_context(db, website_id, context)
    service_types = [
        _get_or_create_service_type(db, service.service_type)
        for service in payload.services
    ]
    website.services = [
        WebsiteService(
            service_type=service_types[index],
            direction=service.direction,
            amount=service.amount,
            currency_code=service.currency_code,
            price_basis=service.price_basis,
        )
        for index, service in enumerate(payload.services)
    ]
    db.commit()

    saved_services = db.scalars(
        select(WebsiteService)
        .options(selectinload(WebsiteService.service_type))
        .where(WebsiteService.website_id == website_id)
        .order_by(WebsiteService.created_at, WebsiteService.id)
    ).all()
    return [
        WebsiteServiceResponse(
            id=service.id,
            service_type_id=service.service_type_id,
            service_type=service.service_type.name,
            direction=service.direction,
            amount=service.amount,
            currency_code=service.currency_code,
            price_basis=service.price_basis,
        )
        for service in saved_services
    ]


@router.patch("/{website_id}", response_model=WebsiteResponse)
def update_website(
    website_id: UUID,
    payload: WebsiteUpdate,
    context: CurrentContext,
    db: WebsiteSession,
) -> WebsiteResponse:
    website = db.scalar(
        select(Website)
        .options(
            selectinload(Website.services).selectinload(
                WebsiteService.service_type,
            ),
        )
        .where(
            Website.id == website_id,
            Website.organization_id == context.organization_id,
        )
    )
    if website is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website not found.",
        )

    changes = payload.model_dump(exclude_unset=True)
    requested_website_url = changes.pop("website_url", None)
    if requested_website_url is not None:
        domain = normalize_domain(str(requested_website_url))
        if domain is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Enter a valid website URL.",
            )
        duplicate = db.scalar(
            select(Website.id).where(
                Website.organization_id == context.organization_id,
                Website.domain == domain,
                Website.id != website.id,
            )
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A website with this domain already exists.",
            )
        website.domain = domain
        website.tld_domain = extract_tld(domain)
        website.website_url = canonical_website_url(str(requested_website_url))
        website.domain_resolution_needed = False
        website.master_website_id = get_or_create_master_website(
            domain,
            website.website_url,
        )
    if "page_type" in changes:
        website.classification_manual = True
        if changes["page_type"] == "business_listing":
            website.discovery_source = "listing_website"
        else:
            if website.discovery_source == "listing_website":
                website.discovery_source = website.discovery_provider or "manual"
    if "content_rating" in changes or "content_tags" in changes:
        website.content_classification_manual = True
        changes["content_classification_manual"] = True
    for field, value in changes.items():
        setattr(website, field, value)
    ensure_master_website_link(db, website)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A website with this domain already exists.",
        ) from exc
    db.refresh(website)
    for field in (
        "category",
        "page_type",
        "content_rating",
        "content_tags",
        "content_classification_manual",
        "site_topic",
        "language",
    ):
        if field in changes:
            update_master_website_analytics(
                website.master_website_id,
                field,
                changes[field],
                tenant_db=db,
            )
    crawl_job_status = _crawl_job_statuses(db, [website]).get(website.website_url)
    master_analytics = get_master_analytics_by_ids(
        [website.master_website_id]
        if website.master_website_id is not None
        else []
    )
    return _website_response(
        website,
        crawl_job_status if context.is_platform_admin else None,
        include_job_status=context.is_platform_admin,
        master_analytics_data=master_analytics.get(
            website.master_website_id,
            {},
        )
        if website.master_website_id is not None
        else {},
    )


def _get_or_create_service_type(db: Session, name: str) -> ServiceType:
    normalized_name = name.casefold()
    service_type = db.scalar(
        select(ServiceType).where(
            ServiceType.normalized_name == normalized_name,
        )
    )
    if service_type is not None:
        return service_type

    try:
        with db.begin_nested():
            service_type = ServiceType(
                name=name,
                normalized_name=normalized_name,
            )
            db.add(service_type)
            db.flush()
    except IntegrityError:
        service_type = db.scalar(
            select(ServiceType).where(
                ServiceType.normalized_name == normalized_name,
            )
        )
        if service_type is None:
            raise
    return service_type


def _crawl_job_statuses(
    db: Session,
    websites: list[Website],
) -> dict[str, str]:
    website_urls = {website.website_url for website in websites}
    if not website_urls:
        return {}

    jobs = db.execute(
        select(
            WebsiteCrawlJob.website_url,
            WebsiteCrawlJob.status,
        )
        .where(WebsiteCrawlJob.website_url.in_(website_urls))
        .order_by(WebsiteCrawlJob.created_at.desc(), WebsiteCrawlJob.id.desc())
    ).all()
    statuses: dict[str, str] = {}
    for website_url, status in jobs:
        statuses.setdefault(website_url, status)
    return statuses


def _website_response(
    website: Website,
    crawl_job_status: str | None,
    *,
    outreach_from_email: str | None = None,
    crawl_signals: list[CrawlPageClassification] | None = None,
    include_created_by: bool = True,
    include_job_status: bool = True,
    master_analytics_data: dict[str, object] | None = None,
    corpus_analysis: WebsiteCorpusAnalysisResponse | None = None,
    corpus_index: WebsiteAnalyticsIndex | None = None,
    corpus_status: Literal[
        "ready",
        "pending",
        "failed",
        "unavailable",
    ] = "unavailable",
) -> WebsiteResponse:
    master_data = master_analytics_data or {}
    master_site = master_data.get("site")
    if not isinstance(master_site, dict):
        master_site = {}
    master_hypestat = master_data.get("hypestat")
    if not isinstance(master_hypestat, dict):
        master_hypestat = {}
    master_hypestat_payload = master_hypestat.get("payload")
    if not isinstance(master_hypestat_payload, dict):
        master_hypestat_payload = None
    emails_by_normalized: dict[str, str] = {}
    phones_by_normalized: dict[str, str] = {}
    for contact in website.contacts:
        email = (contact.business_email or "").strip()
        if email:
            emails_by_normalized.setdefault(email.casefold(), email)
        phone = (contact.business_phone or "").strip()
        if phone:
            phones_by_normalized.setdefault(phone.casefold(), phone)
    hypestat_summary = _website_hypestat_summary(
        master_hypestat_payload
    )
    master_desktop = _master_pagespeed_summary(
        master_data.get("pagespeed_desktop"),
        "desktop",
    )
    master_mobile = _master_pagespeed_summary(
        master_data.get("pagespeed_mobile"),
        "mobile",
    )
    master_ahrefs = master_data.get("ahrefs")
    if not isinstance(master_ahrefs, dict):
        master_ahrefs = {}
    master_ahrefs_rating = master_ahrefs.get("domain_rating")
    if master_ahrefs_rating is None:
        master_ahrefs_rating = master_site.get("ahrefs_domain_rating")
    category = (
        master_data.get("category")
        or master_site.get("category")
        or website.category
    )
    page_type = (
        master_data.get("page_type")
        or master_site.get("page_type")
        or website.page_type
    )
    topics = (
        master_data.get("site_topic")
        or master_site.get("site_topic")
        or website.site_topic
        or []
    )
    content_rating = (
        master_data.get("content_rating")
        or master_site.get("content_rating")
        or website.content_rating
    )
    content_tags = (
        master_data.get("content_tags")
        or master_site.get("content_tags")
        or website.content_tags
        or []
    )
    language = (
        master_data.get("language")
        or master_site.get("language")
        or website.language
    )
    latest_crawl = master_data.get("latest_crawl")
    if not isinstance(latest_crawl, dict):
        latest_crawl = {}
    master_ahrefs_license = master_ahrefs.get("license_url") or master_site.get(
        "ahrefs_domain_rating_license_url",
    )
    master_ahrefs_fetched_at = master_ahrefs.get("fetched_at") or master_site.get(
        "ahrefs_domain_rating_fetched_at",
    )
    corpus_words = []
    corpus_computed_at = None
    if corpus_index is not None and _current_index_corpus(corpus_index):
        corpus_words = corpus_index.corpus_words
        corpus_computed_at = _as_utc(corpus_index.corpus_computed_at)
    elif corpus_analysis is not None:
        corpus_words = corpus_analysis.words
        corpus_computed_at = corpus_analysis.computed_at
    return WebsiteResponse(
        id=website.id,
        website_url=website.website_url,
        domain=website.domain,
        tld_domain=website.tld_domain,
        emails=sorted(emails_by_normalized.values(), key=str.casefold),
        phones=sorted(phones_by_normalized.values(), key=str.casefold),
        services=[
            WebsiteServiceResponse(
                id=service.id,
                service_type_id=service.service_type_id,
                service_type=service.service_type.name,
                direction=service.direction,
                amount=service.amount,
                currency_code=service.currency_code,
                price_basis=service.price_basis,
            )
            for service in website.services
        ],
        outreach_from_email=outreach_from_email,
        business_name=website.business_name,
        industry=website.industry,
        city=website.city,
        state=website.state,
        software_need=website.software_need,
        lead_score=website.lead_score,
        last_email_sent_at=website.last_email_sent_at,
        domain_resolution_needed=website.domain_resolution_needed,
        favicon_url=master_data.get("favicon_url") or website.favicon_url,
        crawl_id=(
            UUID(str(latest_crawl["id"]))
            if latest_crawl.get("id")
            else website.crawl_id
        ),
        is_crawled=bool(latest_crawl) or website.crawl_id is not None,
        crawl_job_status=(
            (
                crawl_job_status
                or (
                    "succeeded"
                    if latest_crawl or website.crawl_id is not None
                    else None
                )
            )
            if include_job_status
            else None
        ),
        category=category,
        page_type=page_type,
        content_rating=content_rating,
        content_tags=content_tags,
        content_classification_manual=(
            website.content_classification_manual
        ),
        site_topic=topics,
        language=language,
        status=website.status,
        discovery_source=website.discovery_source,
        discovery_provider=website.discovery_provider,
        created_at=website.created_at,
        created_by_email=(
            website.created_by_user.email
            if include_created_by and website.created_by_user is not None
            else None
        ),
        crawled_at=(
            latest_crawl.get("crawled_at")
        ),
        crawl_signals=crawl_signals or [],
        ahrefs_domain_rating=(
            master_ahrefs_rating
            if master_ahrefs_rating is not None
            else website.ahrefs_domain_rating
        ),
        ahrefs_domain_rating_license_url=(
            master_ahrefs_license or website.ahrefs_domain_rating_license_url
        ),
        ahrefs_domain_rating_fetched_at=(
            master_ahrefs_fetched_at or website.ahrefs_domain_rating_fetched_at
        ),
        pagespeed_desktop=master_desktop,
        pagespeed_mobile=master_mobile,
        corpus_words=corpus_words,
        corpus_status=corpus_status,
        corpus_computed_at=corpus_computed_at,
        **hypestat_summary,
    )


def _current_index_corpus(index: WebsiteAnalyticsIndex) -> bool:
    if (
        index.corpus_algorithm_version != 2
        or index.corpus_source_crawled_at is None
        or index.latest_crawled_at is None
        or index.corpus_computed_at is None
    ):
        return False
    return _as_utc(index.corpus_source_crawled_at) == _as_utc(
        index.latest_crawled_at
    )


def _as_utc(value: datetime) -> datetime:
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )


def _master_pagespeed_summary(
    payload: object,
    strategy: Literal["desktop", "mobile"],
) -> PageSpeedScanSummary | None:
    if not isinstance(payload, dict) or not {
        "id",
        "website_url",
        "category_scores",
        "scanned_at",
    }.issubset(payload):
        return None
    return PageSpeedScanSummary.model_validate(
        {
            **payload,
            "strategy": strategy,
        }
    )


def _crawl_signals(
    document: dict[str, object] | None,
) -> list[CrawlPageClassification]:
    if document is None:
        return []
    pages = document.get("pages")
    if not isinstance(pages, list):
        return []
    return [
        CrawlPageClassification.model_validate(page)
        for page in pages
    ]


def _master_crawl_response(
    crawl: dict[str, object],
    document: dict[str, object] | None,
    site_type: str | None,
) -> WebsiteCrawlResponse | None:
    if document is None or not crawl.get("id"):
        return None
    return WebsiteCrawlResponse.model_validate(
        {
            **document,
            "id": crawl["id"],
            "website_url": crawl.get("website_url"),
            "source": crawl.get("source") or "crawler",
            "crawled_at": crawl.get("crawled_at"),
            "site_type": site_type,
            "classification_signals": document.get("pages", []),
        }
    )


def _get_website_for_context(
    db: Session,
    website_id: UUID,
    context: TenantContext,
) -> Website:
    website = db.scalar(
        select(Website).where(
            Website.id == website_id,
            Website.organization_id == context.organization_id,
        )
    )
    if website is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website not found.",
        )
    return website


def _websites_for_context(
    db: Session,
    website_ids: list[UUID],
    context: TenantContext,
) -> list[Website]:
    websites = list(
        db.scalars(
            select(Website).where(
                Website.id.in_(website_ids),
                Website.organization_id == context.organization_id,
            )
        ).all()
    )
    if len(websites) != len(website_ids):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or more websites were not found.",
        )
    return websites


def _website_group_for_context(
    db: Session,
    group_id: UUID,
    context: TenantContext,
) -> WebsiteGroup:
    group = db.scalar(
        select(WebsiteGroup)
        .options(selectinload(WebsiteGroup.websites))
        .where(
            WebsiteGroup.id == group_id,
            WebsiteGroup.organization_id == context.organization_id,
        )
    )
    if group is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website group not found.",
        )
    return group


def _website_hypestat_summary(
    payload: dict[str, object] | None,
) -> dict[str, object]:
    empty_summary: dict[str, object] = {
        "hypestat_monthly_visits": None,
        "hypestat_referring_domains": None,
        "hypestat_global_rank": None,
        "hypestat_country": None,
        "hypestat_referring_domains_by_country": [],
        "hypestat_audience_countries": [],
    }
    if payload is None:
        return empty_summary

    entry = _as_record(payload.get("entry")) or payload
    data = _as_record(entry.get("data"))
    if data is None:
        return empty_summary

    traffic = _as_record(data.get("traffic")) or {}
    rank = _as_record(data.get("rank")) or {}
    country_rank = _as_record(rank.get("country")) or {}
    backlinks = _as_record(data.get("backlinks")) or {}
    referring_domains_by_country = []
    for country_row in _as_records(backlinks.get("by_country")):
        country = country_row.get("country")
        domains = country_row.get("domains")
        if (
            isinstance(country, str)
            and country.strip()
            and isinstance(domains, int)
            and not isinstance(domains, bool)
        ):
            referring_domains_by_country.append(
                {"country": country, "domains": domains}
            )

    audience_countries = []
    raw_audience_countries = traffic.get("countries")
    for country_row in _as_records(raw_audience_countries):
        country = country_row.get("country") or country_row.get("name")
        if isinstance(country, str) and country.strip():
            audience_countries.append(country)
    if isinstance(raw_audience_countries, list):
        audience_countries.extend(
            country
            for country in raw_audience_countries
            if isinstance(country, str) and country.strip()
        )

    country = country_rank.get("country")
    return {
        "hypestat_monthly_visits": _int_or_none(traffic.get("visits_monthly")),
        "hypestat_referring_domains": _int_or_none(
            backlinks.get("referring_domains")
        ),
        "hypestat_global_rank": _int_or_none(rank.get("hypestat")),
        "hypestat_country": country if isinstance(country, str) else None,
        "hypestat_referring_domains_by_country": referring_domains_by_country,
        "hypestat_audience_countries": list(dict.fromkeys(audience_countries)),
    }


def _as_record(value: object) -> dict[str, object] | None:
    return value if isinstance(value, dict) else None


def _as_records(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [record for item in value if (record := _as_record(item)) is not None]


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None
