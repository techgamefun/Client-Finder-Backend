from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Website
from app.schemas.website import WebsiteEnrichmentCountsResponse
from app.services.websites.master_websites import get_master_analytics_by_ids
from app.services.integrations.pagespeed import PAGESPEED_STRATEGIES


def get_website_enrichment_counts(
    db: Session,
) -> WebsiteEnrichmentCountsResponse:
    websites = db.scalars(select(Website)).all()
    if not websites:
        return WebsiteEnrichmentCountsResponse(
            classification_missing_count=0,
            ahrefs_missing_count=0,
            hypestat_missing_count=0,
            pagespeed_missing_scan_count=0,
        )

    analytics_by_id = get_master_analytics_by_ids(
        website.master_website_id
        for website in websites
        if website.master_website_id is not None
    )

    return WebsiteEnrichmentCountsResponse(
        classification_missing_count=sum(
            website.crawl_id is not None
            and (
                not website.page_type
                or not website.site_topic
                or (
                    website.content_rating is None
                    and not website.content_classification_manual
                )
            )
            for website in websites
        ),
        ahrefs_missing_count=sum(
            _ahrefs_domain_rating(
                analytics_by_id.get(website.master_website_id, {})
            )
            is None
            for website in websites
        ),
        hypestat_missing_count=sum(
            not _has_hypestat_profile(
                analytics_by_id.get(website.master_website_id, {}).get(
                    "hypestat",
                )
            )
            for website in websites
        ),
        pagespeed_missing_scan_count=sum(
            strategy
            not in _pagespeed_strategies(
                analytics_by_id.get(website.master_website_id, {}).get(
                    "pagespeed_scans",
                )
            )
            for website in websites
            for strategy in PAGESPEED_STRATEGIES
        ),
    )


def _has_hypestat_profile(value: object) -> bool:
    return (
        isinstance(value, dict)
        and value.get("status") == "succeeded"
        and isinstance(value.get("payload"), dict)
    )


def _ahrefs_domain_rating(value: dict[str, object]) -> object:
    ahrefs = value.get("ahrefs")
    if isinstance(ahrefs, dict) and ahrefs.get("domain_rating") is not None:
        return ahrefs["domain_rating"]
    return value.get("ahrefs_domain_rating")


def _pagespeed_strategies(value: object) -> set[str]:
    if not isinstance(value, dict):
        return set()
    return {
        scan["strategy"]
        for scan in value.values()
        if isinstance(scan, dict)
        and scan.get("strategy") in ("desktop", "mobile")
    }
