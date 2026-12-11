import asyncio
import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import and_, exists, insert, or_, select, update
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.models import (
    Website,
    WebsiteCrawlBatchImport,
    WebsiteCrawlBatchImportChunk,
    WebsiteCrawlBatchImportUrl,
    WebsiteHypeStatFetchJob,
)
from app.schemas.website_crawl import (
    WebsiteCrawlBatchExcludedResponse,
    WebsiteCrawlBatchImportResponse,
)
from app.services.crawl.crawl_jobs import (
    _create_website_crawl_jobs_sync,
    _resolve_website_group,
)
from app.services.normalization import normalize_domain
from app.services.redis_queue import (
    RedisQueueError,
    enqueue_crawl_jobs,
)
from app.services.websites.website_hypestat_jobs import (
    enqueue_hypestat_fetch_jobs,
    mark_hypestat_profiles_pending,
)
from app.services.websites.website_ahrefs_jobs import (
    enqueue_website_ahrefs_domain_rating_jobs,
)
from app.tenant_context import TenantContext

IMPORT_CHUNK_SIZE = 500
IMPORT_STAGE_BATCH_SIZE = 300
IMPORT_WORKER_CONCURRENCY = 4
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
        website_urls=[],
        status="queued",
        total_urls=len(website_urls),
        unique_url_count=len(unique_urls),
        duplicate_count=len(website_urls) - len(unique_urls),
        group_id=group_id,
        organization_id=organization_id,
        created_by_user_id=created_by_user_id,
    )
    db.add(import_job)
    db.flush()
    for start_index in range(0, len(unique_urls), IMPORT_STAGE_BATCH_SIZE):
        end_index = min(start_index + IMPORT_STAGE_BATCH_SIZE, len(unique_urls))
        db.execute(
            insert(WebsiteCrawlBatchImportUrl),
            [
                {
                    "import_id": import_job.id,
                    "url_index": url_index,
                    "website_url": unique_urls[url_index],
                }
                for url_index in range(start_index, end_index)
            ],
        )
    db.add_all(
        [
            WebsiteCrawlBatchImportChunk(
                import_id=import_job.id,
                start_url_index=start_index,
                end_url_index=min(
                    start_index + IMPORT_CHUNK_SIZE,
                    len(unique_urls),
                ),
            )
            for start_index in range(0, len(unique_urls), IMPORT_CHUNK_SIZE)
        ]
    )
    db.commit()
    db.refresh(
        import_job,
        attribute_names=[
            "id",
            "status",
            "total_urls",
            "unique_url_count",
            "processed_url_count",
            "duplicate_count",
            "queued_count",
            "excluded_count",
            "excluded_details",
            "error",
            "created_at",
            "updated_at",
            "completed_at",
        ],
    )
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
        chunk = db.scalar(
            select(WebsiteCrawlBatchImportChunk)
            .join(
                WebsiteCrawlBatchImport,
                WebsiteCrawlBatchImport.id
                == WebsiteCrawlBatchImportChunk.import_id,
            )
            .where(
                WebsiteCrawlBatchImport.status.in_(["queued", "processing"]),
                or_(
                    WebsiteCrawlBatchImportChunk.status == "queued",
                    and_(
                        WebsiteCrawlBatchImportChunk.status == "processing",
                        or_(
                            WebsiteCrawlBatchImportChunk.lease_token.is_(None),
                            WebsiteCrawlBatchImportChunk.lease_expires_at < now,
                        ),
                    ),
                ),
            )
            .order_by(
                WebsiteCrawlBatchImport.updated_at,
                WebsiteCrawlBatchImport.created_at,
                WebsiteCrawlBatchImportChunk.start_url_index,
            )
            .with_for_update(
                skip_locked=True,
                of=WebsiteCrawlBatchImportChunk,
            )
            .limit(1)
        )
        if chunk is not None:
            lease_token = uuid4()
            chunk.status = "processing"
            chunk.lease_token = lease_token
            chunk.lease_expires_at = now + IMPORT_LEASE_DURATION
            db.execute(
                update(WebsiteCrawlBatchImport)
                .where(WebsiteCrawlBatchImport.id == chunk.import_id)
                .values(status="processing", updated_at=now)
            )
            import_id = chunk.import_id
            chunk_id = chunk.id
            db.commit()
            return _process_staged_import_chunk(
                import_id,
                chunk_id,
                lease_token,
                session_factory,
            )

        import_job = db.scalar(
            select(WebsiteCrawlBatchImport)
            .where(
                ~exists(
                    select(WebsiteCrawlBatchImportChunk.id).where(
                        WebsiteCrawlBatchImportChunk.import_id
                        == WebsiteCrawlBatchImport.id,
                    )
                ),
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


def _process_staged_import_chunk(
    import_id: UUID,
    chunk_id: UUID,
    lease_token: UUID,
    session_factory: sessionmaker[Session],
) -> tuple[UUID, list[str], list[UUID], list[UUID]]:
    try:
        with session_factory() as db:
            chunk = db.scalar(
                select(WebsiteCrawlBatchImportChunk)
                .where(
                    WebsiteCrawlBatchImportChunk.id == chunk_id,
                    WebsiteCrawlBatchImportChunk.import_id == import_id,
                    WebsiteCrawlBatchImportChunk.lease_token == lease_token,
                )
                .with_for_update()
            )
            import_job = db.scalar(
                select(WebsiteCrawlBatchImport)
                .where(WebsiteCrawlBatchImport.id == import_id)
            )
            if chunk is None or import_job is None:
                return import_id, [], [], []

            db.info["tenant_context"] = TenantContext(
                organization_id=import_job.organization_id,
                user_id=import_job.created_by_user_id,
                email="",
                role="user",
            )
            chunk_urls = db.scalars(
                select(WebsiteCrawlBatchImportUrl.website_url)
                .where(
                    WebsiteCrawlBatchImportUrl.import_id == import_id,
                    WebsiteCrawlBatchImportUrl.url_index
                    >= chunk.start_url_index,
                    WebsiteCrawlBatchImportUrl.url_index
                    < chunk.end_url_index,
                )
                .order_by(WebsiteCrawlBatchImportUrl.url_index)
            ).all()
            (
                jobs,
                excluded,
                hypestat_job_ids,
                ahrefs_job_ids,
            ) = _create_website_crawl_jobs_sync(
                chunk_urls,
                db,
                group_id=import_job.group_id,
                organization_id=import_job.organization_id,
                created_by_user_id=import_job.created_by_user_id,
                queue_hypestat=True,
                queue_ahrefs=True,
                commit=False,
            )

            import_job = db.scalar(
                select(WebsiteCrawlBatchImport)
                .where(WebsiteCrawlBatchImport.id == import_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if import_job is None:
                raise RuntimeError(
                    f"Website crawl import {import_id} disappeared during processing."
                )
            now = datetime.now(timezone.utc)
            import_job.processed_url_count += len(chunk_urls)
            import_job.next_url_index = import_job.processed_url_count
            import_job.queued_count += len(jobs)
            import_job.excluded_count += len(excluded)
            import_job.excluded_details = [
                *import_job.excluded_details,
                *[
                    {"website_url": item.website_url, "reason": item.reason}
                    for item in excluded
                ],
            ][:MAX_EXCLUDED_DETAILS]
            import_job.updated_at = now
            chunk.status = "completed"
            chunk.lease_token = None
            chunk.lease_expires_at = None
            if import_job.processed_url_count >= import_job.unique_url_count:
                import_job.status = "completed"
                import_job.completed_at = now
            else:
                import_job.status = "processing"
                import_job.completed_at = None

            db.commit()
            if hypestat_job_ids:
                hypestat_websites = db.scalars(
                    select(Website)
                    .join(
                        WebsiteHypeStatFetchJob,
                        WebsiteHypeStatFetchJob.website_id == Website.id,
                    )
                    .where(WebsiteHypeStatFetchJob.id.in_(hypestat_job_ids))
                ).all()
                mark_hypestat_profiles_pending(hypestat_websites)
            job_ids = [str(job.id) for job in jobs]
            return import_id, job_ids, hypestat_job_ids, ahrefs_job_ids
    except Exception as exc:
        _mark_import_chunk_failed(
            import_id,
            chunk_id,
            lease_token,
            str(exc),
            session_factory,
        )
        logger.exception(
            "Website crawl import %s chunk %s failed.",
            import_id,
            chunk_id,
        )
        return import_id, [], [], []


def _mark_import_chunk_failed(
    import_id: UUID,
    chunk_id: UUID,
    lease_token: UUID,
    error: str,
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as db:
        chunk = db.scalar(
            select(WebsiteCrawlBatchImportChunk).where(
                WebsiteCrawlBatchImportChunk.id == chunk_id,
                WebsiteCrawlBatchImportChunk.import_id == import_id,
                WebsiteCrawlBatchImportChunk.lease_token == lease_token,
            )
        )
        import_job = db.scalar(
            select(WebsiteCrawlBatchImport)
            .where(WebsiteCrawlBatchImport.id == import_id)
            .with_for_update()
        )
        if chunk is None or import_job is None:
            return
        chunk.status = "failed"
        chunk.lease_token = None
        chunk.lease_expires_at = None
        import_job.status = "failed"
        import_job.error = error[:2000]
        import_job.completed_at = datetime.now(timezone.utc)
        import_job.updated_at = datetime.now(timezone.utc)
        db.commit()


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
    await asyncio.gather(
        *[
            _run_website_crawl_import_worker_loop(session_factory)
            for _ in range(IMPORT_WORKER_CONCURRENCY)
        ]
    )


async def _run_website_crawl_import_worker_loop(
    session_factory: sessionmaker[Session],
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
