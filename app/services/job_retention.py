import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import SessionLocal
from app.models import (
    PageSpeedScanJob,
    WebsiteAhrefsDomainRatingJob,
    WebsiteClassificationJob,
    WebsiteCorpusAnalysisJob,
    WebsiteCrawlBatchImport,
    WebsiteCrawlJob,
    WebsiteHypeStatFetchJob,
)


logger = logging.getLogger(__name__)

_JOB_TABLES = (
    PageSpeedScanJob,
    WebsiteAhrefsDomainRatingJob,
    WebsiteClassificationJob,
    WebsiteCorpusAnalysisJob,
    WebsiteCrawlJob,
    WebsiteHypeStatFetchJob,
)
_JOB_RETENTION_STATUSES = {
    PageSpeedScanJob: ("succeeded", "failed", "skipped"),
    WebsiteAhrefsDomainRatingJob: ("succeeded", "failed", "skipped"),
    WebsiteClassificationJob: ("succeeded", "failed", "skipped"),
    WebsiteCorpusAnalysisJob: ("succeeded", "failed", "skipped"),
    WebsiteCrawlJob: ("succeeded", "failed"),
    WebsiteHypeStatFetchJob: ("succeeded", "failed", "skipped"),
}


def cleanup_expired_job_records(db: Session) -> dict[str, int]:
    now = datetime.now(timezone.utc)
    deleted: dict[str, int] = {}
    for table in _JOB_TABLES:
        cutoff_by_status = {
            "succeeded": now
            - timedelta(days=settings.succeeded_job_retention_days),
            "failed": now - timedelta(days=settings.failed_job_retention_days),
            "skipped": now
            - timedelta(days=settings.cancelled_job_retention_days),
        }
        table_deleted = 0
        for status in _JOB_RETENTION_STATUSES[table]:
            cutoff = cutoff_by_status[status]
            candidates = db.scalars(
                select(table.id)
                .where(
                    table.status == status,
                    table.completed_at.is_not(None),
                    table.completed_at < cutoff,
                )
                .limit(settings.job_retention_batch_size)
            ).all()
            if candidates:
                db.execute(
                    delete(table).where(table.id.in_(candidates))
                )
                table_deleted += len(candidates)
        deleted[table.__tablename__] = table_deleted

    import_cutoff = now - timedelta(
        days=settings.completed_import_retention_days,
    )
    import_candidates = db.scalars(
        select(WebsiteCrawlBatchImport.id)
        .where(
            WebsiteCrawlBatchImport.status.in_(("completed", "failed")),
            WebsiteCrawlBatchImport.completed_at.is_not(None),
            WebsiteCrawlBatchImport.completed_at < import_cutoff,
        )
        .limit(settings.job_retention_batch_size)
    ).all()
    if import_candidates:
        db.execute(
            delete(WebsiteCrawlBatchImport).where(
                WebsiteCrawlBatchImport.id.in_(import_candidates)
            )
        )
    deleted[WebsiteCrawlBatchImport.__tablename__] = (
        len(import_candidates)
    )
    db.commit()
    return deleted


async def run_job_retention_worker(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> None:
    while True:
        try:
            if settings.job_retention_enabled:
                with session_factory() as db:
                    deleted = cleanup_expired_job_records(db)
                if any(deleted.values()):
                    logger.info(
                        "Removed expired job metadata: %s",
                        deleted,
                    )
            await asyncio.sleep(settings.job_retention_interval_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Job retention cleanup failed.")
            await asyncio.sleep(settings.job_retention_interval_seconds)
