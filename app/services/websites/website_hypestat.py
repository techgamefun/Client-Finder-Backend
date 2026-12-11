from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import Website
from app.services.integrations.hypestat import HypeStatFetchResult, fetch_hypestat_profiles
from app.services.application_settings import get_hypestat_settings
from app.services.websites.master_websites import (
    ensure_master_website_link,
    update_master_website_analytics,
)


async def refetch_website_hypestat_profile(
    website_id: UUID,
    db: Session,
) -> dict[str, object]:
    domain, api_key = await run_in_threadpool(
        _prepare_hypestat_refetch,
        website_id,
        db,
    )
    results = await fetch_hypestat_profiles([domain], api_key)
    result = results.get(domain) or results.get(domain.casefold())
    return await run_in_threadpool(
        _persist_hypestat_result,
        website_id,
        result,
        db,
    )


def _prepare_hypestat_refetch(
    website_id: UUID,
    db: Session,
) -> tuple[str, str | None]:
    website = db.get(Website, website_id)
    if website is None:
        raise HTTPException(
            status_code=404,
            detail="Website not found.",
        )

    hypestat_settings = get_hypestat_settings(db)
    return website.domain, hypestat_settings.api_key


def _persist_hypestat_result(
    website_id: UUID,
    result: HypeStatFetchResult | None,
    db: Session,
) -> dict[str, object]:
    website = db.get(Website, website_id)
    if website is None:
        raise HTTPException(
            status_code=404,
            detail="Website not found.",
        )
    if result is None:
        profile_status = "failed"
        payload = None
        error = "HypeStat lookup returned no result for this website."
    else:
        profile_status = result.status
        payload = result.payload
        error = result.error

    checked_at = datetime.now(timezone.utc)
    fetched_at = checked_at if profile_status == "succeeded" else None
    master_website_id = ensure_master_website_link(db, website)
    profile = {
        "status": profile_status,
        "payload": payload,
        "error": error,
        "checked_at": checked_at,
        "fetched_at": fetched_at,
    }
    update_master_website_analytics(
        master_website_id,
        "hypestat",
        profile,
        tenant_db=db,
    )
    db.commit()
    return profile
