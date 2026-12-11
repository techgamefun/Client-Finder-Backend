import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from app.database import SessionLocal
from app.models import WebsiteAnalyticsSnapshot
from app.schemas.website_analytics import (
    WebsiteAnalyticsPendingResponse,
    WebsiteAnalyticsResponse,
)
from app.services.websites.website_analytics import build_website_analytics
from app.tenant_context import TenantContext, reset_tenant_context, set_tenant_context


SNAPSHOT_TTL = timedelta(minutes=5)
REFRESH_RETRY_DELAY = timedelta(seconds=30)
REFRESH_LEASE_DURATION = timedelta(minutes=15)
WORKER_POLL_INTERVAL = 1
logger = logging.getLogger(__name__)


def get_website_analytics_snapshot(
    db: Session,
    organization_id: UUID,
) -> WebsiteAnalyticsResponse | WebsiteAnalyticsPendingResponse:
    now = datetime.now(timezone.utc)
    snapshot = db.get(WebsiteAnalyticsSnapshot, organization_id)
    if snapshot is None:
        statement = _insert_snapshot_statement(db, organization_id, now)
        db.execute(statement)
        db.commit()
        return WebsiteAnalyticsPendingResponse()

    snapshot_is_stale = (
        snapshot.payload is None
        or snapshot.generated_at is None
        or _as_utc(snapshot.generated_at) <= now - SNAPSHOT_TTL
    )
    lease_is_free = (
        snapshot.lease_expires_at is None
        or _as_utc(snapshot.lease_expires_at) <= now
    )
    if (
        snapshot_is_stale
        and lease_is_free
        and _as_utc(snapshot.refresh_requested_at)
        <= now - REFRESH_RETRY_DELAY
    ):
        db.execute(
            update(WebsiteAnalyticsSnapshot)
            .where(
                WebsiteAnalyticsSnapshot.organization_id == organization_id,
                or_(
                    WebsiteAnalyticsSnapshot.generated_at.is_(None),
                    WebsiteAnalyticsSnapshot.generated_at
                    <= now - SNAPSHOT_TTL,
                ),
                or_(
                    WebsiteAnalyticsSnapshot.lease_expires_at.is_(None),
                    WebsiteAnalyticsSnapshot.lease_expires_at <= now,
                ),
                WebsiteAnalyticsSnapshot.refresh_requested_at
                <= now - REFRESH_RETRY_DELAY,
            )
            .values(refresh_requested_at=now)
            .execution_options(synchronize_session=False)
        )
        db.commit()

    if snapshot.payload is None:
        return WebsiteAnalyticsPendingResponse()
    return WebsiteAnalyticsResponse.model_validate(snapshot.payload)


def process_next_website_analytics_refresh(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> bool:
    now = datetime.now(timezone.utc)
    with session_factory() as db:
        snapshot = db.scalar(
            select(WebsiteAnalyticsSnapshot)
            .where(
                WebsiteAnalyticsSnapshot.refresh_requested_at <= now,
                or_(
                    WebsiteAnalyticsSnapshot.generated_at.is_(None),
                    WebsiteAnalyticsSnapshot.generated_at
                    < WebsiteAnalyticsSnapshot.refresh_requested_at,
                ),
                or_(
                    WebsiteAnalyticsSnapshot.lease_expires_at.is_(None),
                    WebsiteAnalyticsSnapshot.lease_expires_at <= now,
                ),
            )
            .order_by(WebsiteAnalyticsSnapshot.refresh_requested_at)
            .with_for_update(skip_locked=True)
            .limit(1)
        )
        if snapshot is None:
            return False
        organization_id = snapshot.organization_id
        requested_at = snapshot.refresh_requested_at
        snapshot.lease_expires_at = now + REFRESH_LEASE_DURATION
        db.commit()

    tenant_context = TenantContext(
        organization_id=organization_id,
        user_id=None,
        email="",
        role="system",
    )
    tenant_token = set_tenant_context(tenant_context)
    try:
        with session_factory() as db:
            analytics = build_website_analytics(db, tenant_context)
        analytics = analytics.model_copy(
            update={"generated_at": datetime.now(timezone.utc)},
        )
        with session_factory() as db:
            snapshot = db.get(WebsiteAnalyticsSnapshot, organization_id)
            if snapshot is None:
                raise RuntimeError(
                    "Website analytics snapshot disappeared during refresh."
                )
            snapshot.payload = analytics.model_dump(mode="json")
            snapshot.generated_at = analytics.generated_at
            snapshot.lease_expires_at = None
            db.commit()
    except Exception:
        with session_factory() as db:
            db.execute(
                update(WebsiteAnalyticsSnapshot)
                .where(
                    WebsiteAnalyticsSnapshot.organization_id == organization_id,
                    WebsiteAnalyticsSnapshot.refresh_requested_at == requested_at,
                )
                .values(
                    lease_expires_at=None,
                    refresh_requested_at=(
                        datetime.now(timezone.utc) + REFRESH_RETRY_DELAY
                    ),
                )
                .execution_options(synchronize_session=False)
            )
            db.commit()
        raise
    finally:
        reset_tenant_context(tenant_token)
    return True


async def run_website_analytics_snapshot_worker(
    session_factory: sessionmaker[Session] = SessionLocal,
) -> None:
    while True:
        try:
            processed = await run_in_threadpool(
                process_next_website_analytics_refresh,
                session_factory,
            )
            if not processed:
                await asyncio.sleep(WORKER_POLL_INTERVAL)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Website analytics snapshot refresh failed.")
            await asyncio.sleep(WORKER_POLL_INTERVAL)


def _insert_snapshot_statement(
    db: Session,
    organization_id: UUID,
    now: datetime,
) -> Any:
    values = {
        "organization_id": organization_id,
        "refresh_requested_at": now,
    }
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        return postgresql_insert(WebsiteAnalyticsSnapshot).values(
            **values,
        ).on_conflict_do_nothing(
            index_elements=[WebsiteAnalyticsSnapshot.organization_id],
        )
    if dialect_name == "sqlite":
        return sqlite_insert(WebsiteAnalyticsSnapshot).values(
            **values,
        ).on_conflict_do_nothing(
            index_elements=[WebsiteAnalyticsSnapshot.organization_id],
        )
    raise RuntimeError(
        f"Website analytics snapshots do not support {dialect_name!r}."
    )


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
