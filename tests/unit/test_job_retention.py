from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select

from app.models import WebsiteCrawlJob
from app.services.job_retention import cleanup_expired_job_records
from app.tenant_context import TenantContext
from conftest import TestingSessionLocal


def test_cleanup_removes_only_expired_terminal_job_metadata(
    client,
    monkeypatch,
):
    now = datetime.now(timezone.utc)
    with TestingSessionLocal() as db:
        db.info["tenant_context"] = TenantContext(
            organization_id=UUID("00000000-0000-0000-0000-000000000001"),
            user_id=UUID("00000000-0000-0000-0000-000000000002"),
            email="retention@example.com",
            role="system",
        )
        expired_succeeded = WebsiteCrawlJob(
            website_url="https://expired.example/",
            status="succeeded",
            completed_at=now - timedelta(days=100),
        )
        expired_failed = WebsiteCrawlJob(
            website_url="https://failed.example/",
            status="failed",
            completed_at=now - timedelta(days=200),
        )
        active = WebsiteCrawlJob(
            website_url="https://active.example/",
            status="queued",
            completed_at=None,
        )
        recent = WebsiteCrawlJob(
            website_url="https://recent.example/",
            status="succeeded",
            completed_at=now - timedelta(days=5),
        )
        db.add_all([expired_succeeded, expired_failed, active, recent])
        db.commit()

        monkeypatch.setattr(
            "app.services.job_retention.settings.succeeded_job_retention_days",
            90,
        )
        monkeypatch.setattr(
            "app.services.job_retention.settings.failed_job_retention_days",
            180,
        )
        deleted = cleanup_expired_job_records(db)
        remaining = db.scalars(
            select(WebsiteCrawlJob).order_by(WebsiteCrawlJob.website_url)
        ).all()

    assert deleted["website_crawl_jobs"] == 2
    assert [job.website_url for job in remaining] == [
        "https://active.example/",
        "https://recent.example/",
    ]
