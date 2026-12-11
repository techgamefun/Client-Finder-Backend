from datetime import datetime, timezone
from statistics import median
from typing import Any
from uuid import UUID

from sqlalchemy import func, literal, select
from sqlalchemy.orm import Session

from app.models import (
    SearchKeyword,
    Website,
    website_search_keywords,
)
from app.schemas.website_analytics import (
    WebsiteAnalyticsBreakdown,
    WebsiteAnalyticsCoverage,
    WebsiteContentKeywordAnalytics,
    WebsiteAnalyticsDomainRating,
    WebsiteAnalyticsPageSpeedDevice,
    WebsiteDiscoveryKeyword,
    WebsiteDiscoveryKeywordAnalytics,
    WebsiteAnalyticsResponse,
    WebsiteKeywordTerm,
)
from app.tenant_context import TenantContext
from app.services.websites.master_websites import (
    MasterWebsiteAnalyticsAggregate,
    get_master_website_analytics_aggregate,
)


PAGE_SPEED_CATEGORIES = (
    "performance",
    "accessibility",
    "best-practices",
    "seo",
)
DOMAIN_RATING_BANDS = (
    ("0-19", 0, 20),
    ("20-39", 20, 40),
    ("40-59", 40, 60),
    ("60-79", 60, 80),
    ("80-100", 80, 101),
)
TOP_KEYWORD_COUNT = 10


def build_website_analytics(
    db: Session,
    context: TenantContext,
) -> WebsiteAnalyticsResponse:
    organization_id = context.organization_id
    website_scope = Website.organization_id == organization_id
    total_websites = int(
        db.scalar(
            select(func.count(Website.id)).where(website_scope),
        )
        or 0
    )
    crawled_websites = int(
        db.scalar(
            select(func.count(Website.id)).where(
                website_scope,
                Website.crawl_id.is_not(None),
            ),
        )
        or 0
    )

    def breakdown(column: Any) -> list[WebsiteAnalyticsBreakdown]:
        rows = db.execute(
            select(
                func.coalesce(column, literal("unclassified")).label("key"),
                func.count(Website.id).label("count"),
            )
            .where(website_scope)
            .group_by("key")
            .order_by(func.count(Website.id).desc(), "key")
        ).all()
        return [
            WebsiteAnalyticsBreakdown(
                key=str(row.key),
                count=int(row.count),
                percentage=_percentage(int(row.count), total_websites),
            )
            for row in rows
        ]

    discovery_source = func.coalesce(
        Website.discovery_provider,
        Website.discovery_source,
    )
    master_aggregate = get_master_website_analytics_aggregate(
        (
            (row.id, row.master_website_id, row.crawl_id)
            for row in db.execute(
                select(
                    Website.id,
                    Website.master_website_id,
                    Website.crawl_id,
                ).where(website_scope)
            ).yield_per(1_000)
        )
    )
    rating_values = master_aggregate.rating_values
    rating_distribution = [
        WebsiteAnalyticsBreakdown(
            key=label,
            count=sum(lower <= value < upper for value in rating_values),
            percentage=_percentage(
                sum(lower <= value < upper for value in rating_values),
                len(rating_values),
            ),
        )
        for label, lower, upper in DOMAIN_RATING_BANDS
    ]

    pagespeed_by_strategy = {
        strategy: _pagespeed_summary(master_aggregate, strategy)
        for strategy in ("desktop", "mobile")
    }
    pagespeed_any_count = master_aggregate.pagespeed_any_count
    desktop_count = pagespeed_by_strategy["desktop"].scanned_websites
    mobile_count = pagespeed_by_strategy["mobile"].scanned_websites
    content_keywords = _content_keyword_analytics(
        master_aggregate,
        crawled_websites=crawled_websites,
    )
    discovery_keywords = _discovery_keyword_analytics(
        db,
        organization_id=organization_id,
        total_websites=total_websites,
    )
    return WebsiteAnalyticsResponse(
        generated_at=datetime.now(timezone.utc),
        total_websites=total_websites,
        crawled_websites=crawled_websites,
        crawled_percentage=_percentage(crawled_websites, total_websites)
        if total_websites
        else None,
        coverage=WebsiteAnalyticsCoverage(
            domain_rating=len(rating_values),
            hypestat=master_aggregate.hypestat_count,
            pagespeed_any=pagespeed_any_count,
            pagespeed_desktop=desktop_count,
            pagespeed_mobile=mobile_count,
        ),
        status_breakdown=breakdown(Website.status),
        discovery_source_breakdown=breakdown(discovery_source),
        site_type_breakdown=breakdown(Website.category),
        page_type_breakdown=breakdown(Website.page_type),
        domain_rating=WebsiteAnalyticsDomainRating(
            count=len(rating_values),
            average=_rounded(sum(rating_values) / len(rating_values))
            if rating_values
            else None,
            median=_rounded(median(rating_values)) if rating_values else None,
            distribution=rating_distribution,
        ),
        pagespeed_desktop=pagespeed_by_strategy["desktop"],
        pagespeed_mobile=pagespeed_by_strategy["mobile"],
        content_keywords=content_keywords,
        discovery_keywords=discovery_keywords,
    )


def _content_keyword_analytics(
    aggregate: MasterWebsiteAnalyticsAggregate,
    *,
    crawled_websites: int,
) -> WebsiteContentKeywordAnalytics:
    return WebsiteContentKeywordAnalytics(
        analyzed_websites=aggregate.analyzed_websites,
        crawled_websites=crawled_websites,
        unique_words=len(aggregate.word_counts),
        unique_phrases=len(aggregate.phrase_counts),
        top_words=_top_keyword_terms(
            aggregate.word_counts,
            aggregate.analyzed_websites,
        ),
        top_phrases=_top_keyword_terms(
            aggregate.phrase_counts,
            aggregate.analyzed_websites,
        ),
    )


def _top_keyword_terms(
    counts: dict[str, int],
    denominator: int,
) -> list[WebsiteKeywordTerm]:
    return [
        WebsiteKeywordTerm(
            keyword=keyword,
            website_count=count,
            website_percentage=_percentage(count, denominator),
        )
        for keyword, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0]),
        )[:TOP_KEYWORD_COUNT]
    ]


def _discovery_keyword_analytics(
    db: Session,
    *,
    organization_id: Any,
    total_websites: int,
) -> WebsiteDiscoveryKeywordAnalytics:
    rows = db.execute(
        select(
            SearchKeyword.id,
            SearchKeyword.keyword,
            website_search_keywords.c.website_id,
        )
        .join(
            website_search_keywords,
            website_search_keywords.c.search_keyword_id == SearchKeyword.id,
        )
        .join(
            Website,
            Website.id == website_search_keywords.c.website_id,
        )
        .where(
            SearchKeyword.organization_id == organization_id,
            Website.organization_id == organization_id,
        )
    ).yield_per(1_000)
    query_data: dict[str, dict[str, Any]] = {}
    linked_website_ids: set[Any] = set()
    for row in rows:
        keyword = " ".join(row.keyword.casefold().split())
        if not keyword:
            continue
        linked_website_ids.add(row.website_id)
        aggregate = query_data.setdefault(
            keyword,
            {"website_ids": set(), "search_ids": set()},
        )
        aggregate["website_ids"].add(row.website_id)
        aggregate["search_ids"].add(row.id)

    top_queries = sorted(
        query_data.items(),
        key=lambda item: (
            -len(item[1]["website_ids"]),
            -len(item[1]["search_ids"]),
            item[0],
        ),
    )[:TOP_KEYWORD_COUNT]
    return WebsiteDiscoveryKeywordAnalytics(
        unique_queries=len(query_data),
        linked_websites=len(linked_website_ids),
        top_queries=[
            WebsiteDiscoveryKeyword(
                keyword=keyword,
                website_count=len(aggregate["website_ids"]),
                website_percentage=_percentage(
                    len(aggregate["website_ids"]),
                    total_websites,
                ),
                search_count=len(aggregate["search_ids"]),
            )
            for keyword, aggregate in top_queries
        ],
    )


def _pagespeed_summary(
    aggregate: MasterWebsiteAnalyticsAggregate,
    strategy: str,
) -> WebsiteAnalyticsPageSpeedDevice:
    return WebsiteAnalyticsPageSpeedDevice(
        scanned_websites=aggregate.pagespeed_counts[strategy],
        averages={
            category: (
                _rounded(
                    aggregate.pagespeed_sums[strategy][category]
                    / aggregate.pagespeed_value_counts[strategy][category]
                )
                if aggregate.pagespeed_value_counts[strategy][category]
                else None
            )
            for category in PAGE_SPEED_CATEGORIES
        },
        performance_distribution=[
            WebsiteAnalyticsBreakdown(
                key=label,
                count=aggregate.pagespeed_performance_bands[strategy][label],
                percentage=_percentage(
                    aggregate.pagespeed_performance_bands[strategy][label],
                    sum(
                        aggregate.pagespeed_performance_bands[strategy].values()
                    ),
                ),
            )
            for label in (
                "poor",
                "needs_improvement",
                "good",
            )
        ],
    )


def _percentage(count: int, total: int) -> float:
    return _rounded(count / total * 100) if total else 0.0


def _rounded(value: float) -> float:
    return round(value, 1)


