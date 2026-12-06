import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.models import (
    Website,
    WebsiteCrawlBatchImport,
    WebsiteHypeStatFetchJob,
)
from app.schemas.website_crawl import (
    WebsiteCrawlBatchExcludedResponse,
    WebsiteCrawlBatchImportResponse,
)
from app.services.crawl_jobs import (
    _create_website_crawl_jobs_sync,
    _resolve_website_group,
)
from app.services.normalization import normalize_domain
from app.services.redis_queue import (
    RedisQueueError,
    enqueue_crawl_jobs,
)
from app.services.website_hypestat_jobs import (
    enqueue_hypestat_fetch_jobs,
    mark_hypestat_profiles_pending,
)
from app.services.website_ahrefs_jobs import (
    enqueue_website_ahrefs_domain_rating_jobs,
)
from app.tenant_context import TenantContext

IMPORT_CHUNK_SIZE = 100
IMPORT_LEASE_DURATION = timedelta(minutes=15)
IMPORT_POLL_INTERVAL = 0.5
MAX_EXCLUDED_DETAILS = 50
logger = logging.getLogger(__name__)


def create_website_crawl_import(
    db: Session,
    website_urls: list[str],
    *,
    organization_id: UUID,
    created_by_user_id: UUID,
    group_id: UUID | None = None,
    new_group_name: str | None = None,
) -> WebsiteCrawlBatchImportResponse:
    group = _resolve_website_group(
        db,
        group_id=group_id,
        new_group_name=new_group_name,
        organization_id=organization_id,
        created_by_user_id=created_by_user_id,
    )
    if group is not None:
        db.add(group)
        db.flush()
        group_id = group.id

    unique_urls: list[str] = []
    seen_domains: set[str] = set()
    for website_url in website_urls:
        domain = normalize_domain(website_url)
        if domain is None:
            raise ValueError(
                f"Could not determine a website domain from {website_url!r}."
            )
        if domain not in seen_domains:
            seen_domains.add(domain)
            unique_urls.append(website_url)

    import_job = WebsiteCrawlBatchImport(
        website_urls=unique_urls,
        status="queued",
        total_urls=len(website_urls),
        unique_url_count=len(unique_urls),
        duplicate_count=len(website_urls) - len(unique_urls),
        group_id=group_id,
        organization_id=organization_id,
        created_by_user_id=created_by_user_id,
    )
    db.add(import_job)
    db.commit()
    db.refresh(import_job)
    return _serialize_import(import_job)


def get_website_crawl_import(
    import_id: UUID,
    db: Session,
) -> WebsiteCrawlBatchImportResponse:
    import_job = db.scalar(
        select(WebsiteCrawlBatchImport).where(
            WebsiteCrawlBatchImport.id == import_id,
        )
    )
    if import_job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Website crawl import not found.",
        )
    return _serialize_import(import_job)


def _serialize_import(
    import_job: WebsiteCrawlBatchImport,
) -> WebsiteCrawlBatchImportResponse:
    return WebsiteCrawlBatchImportResponse(
        id=import_job.id,
        status=import_job.status,
        total_urls=import_job.total_urls,
        unique_url_count=import_job.unique_url_count,
        processed_url_count=import_job.processed_url_count,
        duplicate_count=import_job.duplicate_count,
        queued_count=import_job.queued_count,
        excluded_count=import_job.excluded_count,
        excluded_details=[
            WebsiteCrawlBatchExcludedResponse(**detail)
            for detail in import_job.excluded_details
        ],
        error=import_job.error,
        created_at=import_job.created_at,
        updated_at=import_job.updated_at,
        completed_at=import_job.completed_at,
    )


def process_next_website_crawl_import(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> tuple[UUID, list[str], list[UUID], list[UUID]] | None:
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        import_job = db.scalar(
            select(WebsiteCrawlBatchImport)
            .where(
                or_(
                    WebsiteCrawlBatchImport.status == "queued",
                    and_(
                        WebsiteCrawlBatchImport.status == "processing",
                        or_(
                            WebsiteCrawlBatchImport.lease_token.is_(None),
                            WebsiteCrawlBatchImport.lease_expires_at < now,
                        ),
                    ),
                )
            )
            .order_by(
                WebsiteCrawlBatchImport.updated_at,
                WebsiteCrawlBatchImport.created_at,
            )
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if import_job is None:
            return None

        lease_token = uuid4()
        import_job.status = "processing"
        import_job.lease_token = lease_token
        import_job.lease_expires_at = now + IMPORT_LEASE_DURATION
        import_job.updated_at = now
        import_id = import_job.id
        db.commit()

    return _process_import_chunk(
        import_id,
        lease_token,
        session_factory,
    )


def _process_import_chunk(
    import_id: UUID,
    lease_token: UUID,
    session_factory: sessionmaker[Session],
) -> tuple[UUID, list[str], list[UUID], list[UUID]]:
    try:
        with session_factory() as db:
            import_job = db.scalar(
                select(WebsiteCrawlBatchImport)
                .where(
                    WebsiteCrawlBatchImport.id == import_id,
                    WebsiteCrawlBatchImport.lease_token == lease_token,
                )
                .with_for_update()
            )
            if import_job is None:
                return import_id, [], [], []

            db.info["tenant_context"] = TenantContext(
                organization_id=import_job.organization_id,
                user_id=import_job.created_by_user_id,
                email="",
                role="user",
            )
            start_index = import_job.next_url_index
            chunk = import_job.website_urls[
                start_index : start_index + IMPORT_CHUNK_SIZE
            ]
            (
                jobs,
                excluded,
                hypestat_job_ids,
                ahrefs_job_ids,
            ) = _create_website_crawl_jobs_sync(
                chunk,
                db,
                group_id=import_job.group_id,
                organization_id=import_job.organization_id,
                created_by_user_id=import_job.created_by_user_id,
                queue_hypestat=True,
                queue_ahrefs=True,
                commit=False,
            )

            import_job.next_url_index += len(chunk)
            import_job.processed_url_count += len(chunk)
            import_job.queued_count += len(jobs)
            import_job.excluded_count += len(excluded)
            import_job.excluded_details = [
                *import_job.excluded_details,
                *[
                    {"website_url": item.website_url, "reason": item.reason}
                    for item in excluded
                ],
            ][:MAX_EXCLUDED_DETAILS]
            import_job.lease_token = None
            import_job.lease_expires_at = None
            import_job.updated_at = datetime.now(timezone.utc)
            if import_job.next_url_index >= import_job.unique_url_count:
                import_job.status = "completed"
                import_job.completed_at = datetime.now(timezone.utc)
            else:
                import_job.status = "processing"

            db.commit()
            if hypestat_job_ids:
                hypestat_websites = db.scalars(
                    select(Website)
                    .join(
                        WebsiteHypeStatFetchJob,
                        WebsiteHypeStatFetchJob.website_id == Website.id,
                    )
                    .where(
                        WebsiteHypeStatFetchJob.id.in_(hypestat_job_ids)
                    )
                ).all()
                mark_hypestat_profiles_pending(hypestat_websites)
            job_ids = [str(job.id) for job in jobs]
            return import_id, job_ids, hypestat_job_ids, ahrefs_job_ids
    except Exception as exc:
        _mark_import_failed(import_id, lease_token, str(exc), session_factory)
        logger.exception("Website crawl import %s failed.", import_id)
        return import_id, [], [], []


def _mark_import_failed(
    import_id: UUID,
    lease_token: UUID,
    error: str,
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as db:
        import_job = db.scalar(
            select(WebsiteCrawlBatchImport).where(
                WebsiteCrawlBatchImport.id == import_id,
                WebsiteCrawlBatchImport.lease_token == lease_token,
            )
        )
        if import_job is None:
            return
        import_job.status = "failed"
        import_job.error = error[:2000]
        import_job.completed_at = datetime.now(timezone.utc)
        import_job.lease_token = None
        import_job.lease_expires_at = None
        db.commit()


async def run_website_crawl_import_worker(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> None:
    while True:
        try:
            result = await run_in_threadpool(
                process_next_website_crawl_import,
                session_factory,
            )
            if result is None:
                await asyncio.sleep(IMPORT_POLL_INTERVAL)
                continue

            import_id, job_ids, hypestat_job_ids, ahrefs_job_ids = result
            async def dispatch_crawl_jobs() -> None:
                if not job_ids:
                    return
                try:
                    await enqueue_crawl_jobs(job_ids)
                except RedisQueueError:
                    logger.exception(
                        "Could not dispatch %s crawl jobs created by import %s; "
                        "they remain queued for worker recovery.",
                        len(job_ids),
                        import_id,
                    )

            await asyncio.gather(
                dispatch_crawl_jobs(),
                enqueue_hypestat_fetch_jobs(hypestat_job_ids),
                enqueue_website_ahrefs_domain_rating_jobs(ahrefs_job_ids),
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Website crawl import worker iteration failed.")
            await asyncio.sleep(IMPORT_POLL_INTERVAL)
