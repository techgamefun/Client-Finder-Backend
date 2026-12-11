from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.models import (
    SearchKeyword,
    Website,
    WebsiteCrawlJob,
)
from app.schemas.discovery import (
    DiscoveryWebsiteInput,
    DiscoveryWebsiteSaveRequest,
    DiscoveryWebsiteSaveResponse,
    parse_discovery_keywords,
)
from app.services.application_settings import get_hypestat_settings
from app.services.crawl.crawl_jobs import create_website_crawl_job
from app.services.integrations.hypestat import HypeStatFetchResult, fetch_hypestat_profiles
from app.services.websites.master_websites import (
    get_master_analytics_by_ids,
    update_master_website_analytics,
)
from app.services.normalization import normalize_domain
from app.services.websites.website_registry import (
    canonical_website_url,
    upsert_website,
    website_favicon_url,
)


@dataclass(frozen=True)
class _WebsiteSavePreparation:
    unique_count: int
    crawl_queue: list[tuple[DiscoveryWebsiteInput, str]]
    hypestat_targets: list[tuple[UUID, str]]
    hypestat_api_key: str | None
    hypestat_profiles_reused: int
    crawl_jobs_already_present: int


def _matches_recorded_search_keyword(query: str, keyword: str) -> bool:
    if query == keyword:
        return True
    try:
        normalized_query = "\n".join(parse_discovery_keywords(query))
    except ValueError:
        return False
    return normalized_query == keyword


async def save_discovered_websites(
    request: DiscoveryWebsiteSaveRequest,
    db: Session,
) -> DiscoveryWebsiteSaveResponse:
    prepared = await run_in_threadpool(
        _prepare_discovered_websites,
        request,
        db,
    )
    for result, canonical_url in prepared.crawl_queue:
        await create_website_crawl_job(
            canonical_url,
            db,
            discovery_source=result.provider.value,
            discovery_provider=result.provider.value,
        )

    hypestat_results = (
        await fetch_hypestat_profiles(
            [domain for _, domain in prepared.hypestat_targets],
            prepared.hypestat_api_key,
        )
        if prepared.hypestat_targets
        else {}
    )
    if prepared.hypestat_targets:
        await run_in_threadpool(
            _persist_hypestat_profiles,
            prepared.hypestat_targets,
            hypestat_results,
            db,
        )

    hypestat_statuses = [
        (hypestat_results.get(domain) or hypestat_results.get(domain.casefold()))
        for _, domain in prepared.hypestat_targets
    ]
    return DiscoveryWebsiteSaveResponse(
        query=request.query,
        results_found=len(request.results),
        websites_saved=prepared.unique_count,
        crawl_jobs_enqueued=len(prepared.crawl_queue),
        crawl_jobs_already_present=prepared.crawl_jobs_already_present,
        domains_skipped=len(request.results) - prepared.unique_count,
        hypestat_profiles_requested=len(prepared.hypestat_targets),
        hypestat_profiles_reused=prepared.hypestat_profiles_reused,
        hypestat_profiles_succeeded=sum(
            result is not None and result.status == "succeeded"
            for result in hypestat_statuses
        ),
        hypestat_profiles_queued=sum(
            result is not None and result.status == "queued"
            for result in hypestat_statuses
        ),
        hypestat_profiles_failed=sum(
            result is None or result.status not in {"succeeded", "queued"}
            for result in hypestat_statuses
        ),
    )


def _prepare_discovered_websites(
    request: DiscoveryWebsiteSaveRequest,
    db: Session,
) -> _WebsiteSavePreparation:
    if request.search_id is not None:
        search_keyword = db.get(SearchKeyword, request.search_id)
        if search_keyword is None or not _matches_recorded_search_keyword(
            request.query,
            search_keyword.keyword,
        ):
            raise HTTPException(
                status_code=422,
                detail="search_id does not match a recorded search keyword.",
            )
    else:
        search_keyword = SearchKeyword(
            keyword=request.query,
            searched_at=datetime.now(timezone.utc),
        )
        db.add(search_keyword)
        db.flush()

    unique_results: list[tuple[DiscoveryWebsiteInput, str]] = []
    seen_domains: set[str] = set()
    for result in request.results:
        source_url = str(result.url)
        domain = normalize_domain(source_url)
        if domain is None:
            raise HTTPException(
                status_code=422,
                detail=f"Could not determine a domain from {source_url!r}.",
            )
        if domain in seen_domains:
            continue
        seen_domains.add(domain)
        unique_results.append((result, canonical_website_url(source_url)))

    crawl_queue: list[tuple[DiscoveryWebsiteInput, str]] = []
    hypestat_targets: list[tuple[UUID, str]] = []
    hypestat_settings = get_hypestat_settings(db)
    hypestat_profiles_reused = 0
    crawl_jobs_already_present = 0
    for result, canonical_url in unique_results:
        website = upsert_website(
            db,
            canonical_url,
            discovery_source=result.provider.value,
            discovery_provider=result.provider.value,
            favicon_url=website_favicon_url(canonical_url),
        )
        if all(
            keyword.id != search_keyword.id
            for keyword in website.search_keywords
        ):
            website.search_keywords.append(search_keyword)
        if hypestat_settings.auto_fetch_enabled:
            master_data = get_master_analytics_by_ids(
                [website.master_website_id]
                if website.master_website_id is not None
                else []
            )
            hypestat_profile = (
                master_data.get(website.master_website_id, {}).get("hypestat")
                if website.master_website_id is not None
                else None
            )
            if not (
                isinstance(hypestat_profile, dict)
                and hypestat_profile.get("status") == "succeeded"
                and hypestat_profile.get("payload") is not None
            ):
                hypestat_targets.append((website.id, website.domain))
            else:
                hypestat_profiles_reused += 1

        active_job = db.scalar(
            select(WebsiteCrawlJob.id)
            .where(
                WebsiteCrawlJob.website_url == website.website_url,
                WebsiteCrawlJob.status.in_(("queued", "running")),
            )
            .limit(1)
        )
        if website.crawl_id is not None or active_job is not None:
            crawl_jobs_already_present += 1
        else:
            crawl_queue.append((result, canonical_url))

    db.commit()
    return _WebsiteSavePreparation(
        unique_count=len(unique_results),
        crawl_queue=crawl_queue,
        hypestat_targets=hypestat_targets,
        hypestat_api_key=hypestat_settings.api_key,
        hypestat_profiles_reused=hypestat_profiles_reused,
        crawl_jobs_already_present=crawl_jobs_already_present,
    )


def _persist_hypestat_profiles(
    targets: list[tuple[UUID, str]],
    results: dict[str, HypeStatFetchResult],
    db: Session,
) -> None:
    website_ids = [website_id for website_id, _ in targets]
    websites = db.scalars(
        select(Website).where(Website.id.in_(website_ids))
    ).all()
    websites_by_id = {website.id: website for website in websites}
    checked_at = datetime.now(timezone.utc)
    for website_id, domain in targets:
        website = websites_by_id.get(website_id)
        if website is None or website.master_website_id is None:
            raise RuntimeError(
                f"Website {website_id} has no master website identity."
            )
        result = results.get(domain) or results.get(domain.casefold())
        if result is None:
            profile = {
                "status": "failed",
                "payload": None,
                "error": "HypeStat lookup returned no result for this website.",
                "checked_at": checked_at,
                "fetched_at": None,
            }
        else:
            profile = {
                "status": result.status,
                "payload": result.payload,
                "error": result.error,
                "checked_at": checked_at,
                "fetched_at": (
                    checked_at if result.status == "succeeded" else None
                ),
            }
        update_master_website_analytics(
            website.master_website_id,
            "hypestat",
            profile,
            tenant_db=db,
        )
