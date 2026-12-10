import base64
import binascii
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import (
    JSON,
    String,
    and_,
    case,
    cast,
    exists,
    func,
    literal,
    or_,
    select,
)
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Contact,
    ConnectedGmailAccount,
    EmailCampaignDelivery,
    EmailCampaignRecipient,
    ExcludedDomain,
    ServiceType,
    Website,
    WebsiteGroup,
    WebsiteService,
)
from app.services.master_websites import get_master_analytics_by_ids

WebsiteSortKey = Literal[
    "website",
    "emails",
    "website_type",
    "site_topic",
    "service",
    "service_price",
    "language",
    "crawled_at",
    "hypestat_monthly_visits",
    "hypestat_referring_domains",
    "hypestat_global_rank",
    "hypestat_country",
    "hypestat_backlink_countries",
    "hypestat_audience_countries",
    "ahrefs_domain_rating",
    "pagespeed_desktop_performance",
    "pagespeed_desktop_accessibility",
    "pagespeed_desktop_best_practices",
    "pagespeed_desktop_seo",
    "pagespeed_mobile_performance",
    "pagespeed_mobile_accessibility",
    "pagespeed_mobile_best_practices",
    "pagespeed_mobile_seo",
]


def get_latest_outreach_sender_emails(
    db: Session,
    websites: list[Website],
) -> dict[UUID, str]:
    if not websites:
        return {}

    latest_deliveries = (
        select(
            EmailCampaignRecipient.website_id.label("website_id"),
            ConnectedGmailAccount.email_address.label("email_address"),
            func.row_number()
            .over(
                partition_by=EmailCampaignRecipient.website_id,
                order_by=(
                    EmailCampaignDelivery.sent_at.desc(),
                    EmailCampaignDelivery.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .join(
            EmailCampaignDelivery,
            EmailCampaignDelivery.recipient_id == EmailCampaignRecipient.id,
        )
        .join(
            ConnectedGmailAccount,
            ConnectedGmailAccount.id == EmailCampaignDelivery.gmail_account_id,
        )
        .join(Website, Website.id == EmailCampaignRecipient.website_id)
        .where(
            Website.id.in_([website.id for website in websites]),
            Website.organization_id == EmailCampaignRecipient.org_id,
            EmailCampaignRecipient.org_id == EmailCampaignDelivery.org_id,
            EmailCampaignDelivery.org_id == ConnectedGmailAccount.org_id,
        )
        .subquery()
    )
    rows = db.execute(
        select(
            latest_deliveries.c.website_id,
            latest_deliveries.c.email_address,
        ).where(latest_deliveries.c.row_number == 1)
    )
    return dict(rows.all())


def _array_has_string(db: Session, array, value: str):
    if db.get_bind().dialect.name == "sqlite":
        elements = func.json_each(array).table_valued("key", "value")
        return exists(
            select(literal(1))
            .select_from(elements)
            .where(elements.c.value == value)
        )

    elements = func.json_array_elements_text(array).table_valued("value")
    return exists(
        select(literal(1))
        .select_from(elements)
        .where(elements.c.value == value)
    )


def _website_is_not_excluded():
    website_domain = func.lower(Website.domain)
    excluded_domain = func.lower(ExcludedDomain.domain)
    is_excluded = exists(
        select(literal(1))
        .select_from(ExcludedDomain)
        .where(
            ExcludedDomain.organization_id == Website.organization_id,
            or_(
                website_domain == excluded_domain,
                (
                    func.length(website_domain)
                    > func.length(excluded_domain)
                )
                & (
                    func.substr(
                        website_domain,
                        func.length(website_domain)
                        - func.length(excluded_domain),
                    )
                    == literal(".") + excluded_domain
                ),
            ),
        )
        .correlate(Website)
    )
    return ~is_excluded


def _tenant_conditions(
    db: Session,
    *,
    group_id: UUID | None,
    status: str | None,
    page_type: str | None,
    category: str | None,
    discovery_source: str | None,
    service_type: str,
    service_direction: str | None,
    service_currency: str | None,
    minimum_service_price: Decimal | None,
    maximum_service_price: Decimal | None,
) -> list[Any]:
    conditions: list[Any] = [_website_is_not_excluded()]
    if group_id is not None:
        conditions.append(Website.website_groups.any(WebsiteGroup.id == group_id))
    if status:
        conditions.append(Website.status == status)
    if page_type:
        conditions.append(Website.page_type == page_type)
    if category == "unclassified":
        conditions.append(func.json_array_length(Website.site_topic) == 0)
    elif category:
        conditions.append(_array_has_string(db, Website.site_topic, category))
    if discovery_source:
        conditions.append(
            or_(
                Website.discovery_source == discovery_source,
                Website.discovery_provider == discovery_source,
            )
        )

    service_conditions = []
    normalized_service_type = service_type.strip().casefold()
    if normalized_service_type:
        escaped_service_type = (
            normalized_service_type.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        service_conditions.append(
            func.lower(ServiceType.name).like(
                f"%{escaped_service_type}%",
                escape="\\",
            )
        )
    if service_direction:
        service_conditions.append(WebsiteService.direction == service_direction)
    if service_currency:
        service_conditions.append(
            func.upper(WebsiteService.currency_code) == service_currency.upper()
        )
    if minimum_service_price is not None:
        service_conditions.append(WebsiteService.amount >= minimum_service_price)
    if maximum_service_price is not None:
        service_conditions.append(WebsiteService.amount <= maximum_service_price)
    if service_conditions:
        conditions.append(
            exists(
                select(literal(1))
                .select_from(WebsiteService)
                .join(
                    ServiceType,
                    ServiceType.id == WebsiteService.service_type_id,
                )
                .where(
                    WebsiteService.website_id == Website.id,
                    *service_conditions,
                )
                .correlate(Website)
            )
        )
    return conditions


def _hypestat_data(analytics: dict[str, Any]) -> dict[str, Any]:
    profile = analytics.get("hypestat")
    payload = profile.get("payload") if isinstance(profile, dict) else None
    if not isinstance(payload, dict):
        return {}
    entry = payload.get("entry")
    if not isinstance(entry, dict):
        entry = payload
    data = entry.get("data")
    return data if isinstance(data, dict) else {}


def _profile_values(analytics: dict[str, Any]) -> dict[str, Any]:
    data = _hypestat_data(analytics)
    traffic = data.get("traffic")
    backlinks = data.get("backlinks")
    rank = data.get("rank")
    country_rank = rank.get("country") if isinstance(rank, dict) else None
    country = country_rank.get("country") if isinstance(country_rank, dict) else None
    return {
        "hypestat_monthly_visits": (
            traffic.get("visits_monthly") if isinstance(traffic, dict) else None
        ),
        "hypestat_referring_domains": (
            backlinks.get("referring_domains")
            if isinstance(backlinks, dict)
            else None
        ),
        "hypestat_global_rank": (
            rank.get("hypestat") if isinstance(rank, dict) else None
        ),
        "hypestat_country": country,
        "hypestat_backlink_countries": (
            backlinks.get("by_country") if isinstance(backlinks, dict) else []
        ),
        "hypestat_audience_countries": (
            traffic.get("countries") if isinstance(traffic, dict) else []
        ),
    }


def _country_name(value: Any) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        name = value.get("country") or value.get("name")
        return name if isinstance(name, str) else None
    return None


def _master_sort_value(
    sort_by: WebsiteSortKey,
    website: Website,
    analytics: dict[str, Any],
) -> Any:
    if sort_by == "crawled_at":
        crawl = analytics.get("latest_crawl")
        return crawl.get("crawled_at") if isinstance(crawl, dict) else None
    profile_values = _profile_values(analytics)
    if sort_by in profile_values:
        value = profile_values[sort_by]
        if sort_by in {
            "hypestat_backlink_countries",
            "hypestat_audience_countries",
        }:
            return json.dumps(value, sort_keys=True) if value is not None else None
        return value
    if sort_by == "ahrefs_domain_rating":
        ahrefs = analytics.get("ahrefs")
        return (
            ahrefs.get("domain_rating")
            if isinstance(ahrefs, dict)
            else analytics.get("ahrefs_domain_rating")
        )
    if sort_by.startswith("pagespeed_"):
        _, strategy, category = sort_by.split("_", maxsplit=2)
        scan = analytics.get(f"pagespeed_{strategy}")
        scores = scan.get("category_scores") if isinstance(scan, dict) else None
        if isinstance(scores, dict):
            return scores.get(category.replace("_", "-"))
    return None


def _master_filters_match(
    website: Website,
    analytics: dict[str, Any],
    *,
    search: str,
    minimum_monthly_visits: float | None,
    minimum_referring_domains: float | None,
    maximum_global_rank: float | None,
    pagespeed_strategy: str | None,
    pagespeed_category: str | None,
    minimum_pagespeed_score: int | None,
    maximum_pagespeed_score: int | None,
    minimum_ahrefs_domain_rating: float | None,
    maximum_ahrefs_domain_rating: float | None,
    hypestat_country: str | None,
    backlink_country: str | None,
    audience_country: str | None,
) -> bool:
    profile = _profile_values(analytics)
    for key, threshold, comparison in (
        ("hypestat_monthly_visits", minimum_monthly_visits, lambda v, t: v >= t),
        (
            "hypestat_referring_domains",
            minimum_referring_domains,
            lambda v, t: v >= t,
        ),
        ("hypestat_global_rank", maximum_global_rank, lambda v, t: v <= t),
    ):
        value = profile[key]
        if threshold is not None and (
            not isinstance(value, (int, float)) or not comparison(value, threshold)
        ):
            return False

    if minimum_pagespeed_score is not None or maximum_pagespeed_score is not None:
        scan = analytics.get(f"pagespeed_{pagespeed_strategy or 'desktop'}")
        scores = scan.get("category_scores") if isinstance(scan, dict) else None
        score = (
            scores.get((pagespeed_category or "performance").replace("_", "-"))
            if isinstance(scores, dict)
            else None
        )
        if not isinstance(score, int):
            return False
        if minimum_pagespeed_score is not None and score < minimum_pagespeed_score:
            return False
        if maximum_pagespeed_score is not None and score > maximum_pagespeed_score:
            return False

    ahrefs_rating = _master_sort_value("ahrefs_domain_rating", website, analytics)
    if minimum_ahrefs_domain_rating is not None and (
        not isinstance(ahrefs_rating, (int, float))
        or ahrefs_rating < minimum_ahrefs_domain_rating
    ):
        return False
    if maximum_ahrefs_domain_rating is not None and (
        not isinstance(ahrefs_rating, (int, float))
        or ahrefs_rating > maximum_ahrefs_domain_rating
    ):
        return False

    if hypestat_country and profile["hypestat_country"] != hypestat_country:
        return False
    if backlink_country and not any(
        isinstance(item, dict) and item.get("country") == backlink_country
        for item in (profile["hypestat_backlink_countries"] or [])
    ):
        return False
    if audience_country and not any(
        _country_name(item) == audience_country
        for item in (profile["hypestat_audience_countries"] or [])
    ):
        return False

    normalized_search = search.strip().casefold()
    if normalized_search:
        site = analytics.get("site")
        site = site if isinstance(site, dict) else {}
        values = (
            website.website_url,
            website.domain,
            website.category,
            website.page_type,
            website.site_topic,
            website.language,
            website.discovery_source,
            website.discovery_provider,
            website.status,
            analytics.get("category"),
            analytics.get("page_type"),
            analytics.get("site_topic"),
            analytics.get("language"),
            profile["hypestat_monthly_visits"],
            profile["hypestat_referring_domains"],
            profile["hypestat_global_rank"],
            profile["hypestat_country"],
            profile["hypestat_backlink_countries"],
            profile["hypestat_audience_countries"],
            site,
        )
        if not any(
            normalized_search in str(value).casefold()
            for value in values
            if value is not None
        ):
            return False
    return True


def _tenant_sort_column(sort_by: WebsiteSortKey):
    if sort_by == "emails":
        return (
            select(func.min(func.lower(func.trim(Contact.business_email))))
            .where(
                Contact.website_id == Website.id,
                Contact.organization_id == Website.organization_id,
                Contact.business_email.is_not(None),
                func.trim(Contact.business_email) != "",
            )
            .correlate(Website)
            .scalar_subquery()
        )
    if sort_by == "service":
        return (
            select(func.lower(ServiceType.name))
            .select_from(WebsiteService)
            .join(
                ServiceType,
                ServiceType.id == WebsiteService.service_type_id,
            )
            .where(WebsiteService.website_id == Website.id)
            .order_by(WebsiteService.created_at, WebsiteService.id)
            .limit(1)
            .correlate(Website)
            .scalar_subquery()
        )
    if sort_by == "service_price":
        return (
            select(WebsiteService.amount)
            .where(WebsiteService.website_id == Website.id)
            .order_by(WebsiteService.created_at, WebsiteService.id)
            .limit(1)
            .correlate(Website)
            .scalar_subquery()
        )
    return {
        "website": Website.domain,
        "website_type": Website.page_type,
        "site_topic": cast(Website.site_topic, String),
        "language": Website.language,
    }.get(sort_by)


def _normalized_sort_value(value: Any) -> Any:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value.casefold()
        return (
            parsed.replace(tzinfo=timezone.utc)
            if parsed.tzinfo is None
            else parsed.astimezone(timezone.utc)
        )
    return value


def _encode_registry_cursor(website: Website) -> str:
    payload = json.dumps(
        {
            "created_at": website.created_at.isoformat(),
            "id": str(website.id),
        },
        separators=(",", ":"),
    ).encode()
    return base64.urlsafe_b64encode(payload).decode().rstrip("=")


def _decode_registry_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        padding = "=" * (-len(cursor) % 4)
        payload = json.loads(
            base64.urlsafe_b64decode(cursor + padding).decode(),
        )
        created_at = datetime.fromisoformat(payload["created_at"])
        website_id = UUID(payload["id"])
    except (
        KeyError,
        TypeError,
        ValueError,
        UnicodeDecodeError,
        binascii.Error,
        json.JSONDecodeError,
    ) as exc:
        raise ValueError("Invalid website registry cursor.") from exc
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at.astimezone(timezone.utc), website_id


def get_website_registry_page(
    db: Session,
    *,
    limit: int,
    offset: int,
    search: str,
    group_id: UUID | None,
    status: str | None,
    page_type: str | None,
    category: str | None,
    discovery_source: str | None,
    minimum_monthly_visits: float | None,
    minimum_referring_domains: float | None,
    maximum_global_rank: float | None,
    pagespeed_strategy: str | None,
    pagespeed_category: str | None,
    minimum_pagespeed_score: int | None,
    maximum_pagespeed_score: int | None,
    minimum_ahrefs_domain_rating: float | None,
    maximum_ahrefs_domain_rating: float | None,
    hypestat_country: str | None,
    backlink_country: str | None,
    audience_country: str | None,
    service_type: str,
    service_direction: str | None,
    service_currency: str | None,
    minimum_service_price: Decimal | None,
    maximum_service_price: Decimal | None,
    sort_by: WebsiteSortKey | None,
    sort_direction: Literal["ascending", "descending"],
    include_counts: bool = True,
    cursor: str | None = None,
) -> tuple[list[Website], int | None, bool, int, int, str | None]:
    conditions = _tenant_conditions(
        db,
        group_id=group_id,
        status=status,
        page_type=page_type,
        category=category,
        discovery_source=discovery_source,
        service_type=service_type,
        service_direction=service_direction,
        service_currency=service_currency,
        minimum_service_price=minimum_service_price,
        maximum_service_price=maximum_service_price,
    )
    if include_counts:
        website_count, indexed_count = get_website_registry_stats(db)
    else:
        website_count, indexed_count = 0, 0

    page_load_options = (
        selectinload(Website.contacts).load_only(
            Contact.business_email,
            Contact.business_phone,
        ),
        selectinload(Website.services).selectinload(
            WebsiteService.service_type,
        ),
    )
    master_filter_values = (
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
    )
    if (
        not search.strip()
        and sort_by is None
        and all(value is None for value in master_filter_values)
    ):
        total_count = None
        page_offset = offset
        if include_counts:
            total_count = db.scalar(
                select(func.count(Website.id)).where(*conditions)
            ) or 0
            last_offset = max(0, ((total_count - 1) // limit) * limit)
            page_offset = min(offset, last_offset)
        query = (
            select(Website)
            .options(*page_load_options)
            .where(*conditions)
            .order_by(Website.created_at.desc(), Website.id.desc())
        )
        if cursor is not None:
            cursor_created_at, cursor_id = _decode_registry_cursor(cursor)
            query = query.where(
                or_(
                    Website.created_at < cursor_created_at,
                    and_(
                        Website.created_at == cursor_created_at,
                        Website.id < cursor_id,
                    ),
                )
            )
            page_offset = 0
        query = query.limit(limit + 1).offset(page_offset)
        page_results = db.scalars(query).all()
        has_more = len(page_results) > limit
        page_results = page_results[:limit]
        has_more = (
            page_offset + len(page_results) < total_count
            if total_count is not None and cursor is None
            else has_more
        )
        next_cursor = (
            _encode_registry_cursor(page_results[-1])
            if has_more and page_results
            else None
        )
        return (
            page_results,
            total_count,
            has_more,
            indexed_count,
            website_count,
            next_cursor,
        )

    tenant_sort = _tenant_sort_column(sort_by) if sort_by is not None else None
    if tenant_sort is None:
        query = select(Website, literal(None).label("tenant_sort_value"))
    else:
        query = select(Website, tenant_sort.label("tenant_sort_value"))
    query = query.where(*conditions)
    rows = db.execute(query).all()
    analytics_by_id = get_master_analytics_by_ids(
        website.master_website_id
        for website, _ in rows
        if website.master_website_id is not None
    )
    candidates: list[tuple[Website, dict[str, Any], Any]] = []
    for website, tenant_sort_value in rows:
        analytics = (
            analytics_by_id.get(website.master_website_id, {})
            if website.master_website_id is not None
            else {}
        )
        if not _master_filters_match(
            website,
            analytics,
            search=search,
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
        ):
            continue
        candidates.append((website, analytics, tenant_sort_value))

    if sort_by is None:
        candidates.sort(
            key=lambda row: (row[0].created_at, str(row[0].id)),
            reverse=True,
        )
    else:
        def sort_value(row: tuple[Website, dict[str, Any], Any]) -> Any:
            value = (
                _master_sort_value(sort_by, row[0], row[1])
                if sort_by in {
                    "crawled_at",
                    "hypestat_monthly_visits",
                    "hypestat_referring_domains",
                    "hypestat_global_rank",
                    "hypestat_country",
                    "hypestat_backlink_countries",
                    "hypestat_audience_countries",
                    "ahrefs_domain_rating",
                }
                or sort_by.startswith("pagespeed_")
                else row[2]
            )
            normalized = _normalized_sort_value(value)
            return normalized is None, normalized

        candidates.sort(key=lambda row: str(row[0].id), reverse=True)
        candidates.sort(
            key=sort_value,
            reverse=sort_direction == "descending",
        )
        candidates.sort(
            key=lambda row: (
                _master_sort_value(sort_by, row[0], row[1])
                if sort_by in {
                    "crawled_at",
                    "hypestat_monthly_visits",
                    "hypestat_referring_domains",
                    "hypestat_global_rank",
                    "hypestat_country",
                    "hypestat_backlink_countries",
                    "hypestat_audience_countries",
                    "ahrefs_domain_rating",
                }
                or sort_by.startswith("pagespeed_")
                else row[2]
            )
            is None
        )

    total_count = len(candidates)
    last_offset = max(0, ((total_count - 1) // limit) * limit)
    offset = min(offset, last_offset)
    page_candidates = candidates[offset : offset + limit]
    has_more = offset + len(page_candidates) < total_count
    page_ids = [row[0].id for row in page_candidates]
    if not page_ids:
        return [], total_count, False, indexed_count, website_count, None

    page_websites = db.scalars(
        select(Website)
        .options(*page_load_options)
        .where(Website.id.in_(page_ids))
    ).all()
    websites_by_id = {website.id: website for website in page_websites}
    return (
        [websites_by_id[website_id] for website_id in page_ids],
        total_count,
        has_more,
        indexed_count,
        website_count,
        None,
    )


def get_website_registry_stats(db: Session) -> tuple[int, int]:
    website_count, indexed_count = db.execute(
        select(
            func.count(Website.id),
            func.sum(case((Website.crawl_id.is_not(None), 1), else_=0)),
        ).where(_website_is_not_excluded())
    ).one()
    return website_count or 0, indexed_count or 0


def get_website_registry_facets(db: Session) -> dict[str, list[str]]:
    rows = db.execute(
        select(
            Website.id,
            Website.site_topic,
            Website.discovery_source,
            Website.discovery_provider,
            Website.master_website_id,
        )
        .where(
            Website.crawl_id.is_not(None),
            _website_is_not_excluded(),
        )
    ).all()
    analytics_by_id = get_master_analytics_by_ids(
        master_id for _, _, _, _, master_id in rows if master_id is not None
    )
    categories: set[str] = set()
    discovery_sources: set[str] = set()
    hypestat_countries: set[str] = set()
    backlink_countries: set[str] = set()
    audience_countries: set[str] = set()
    for _, site_topic, source, provider, master_id in rows:
        categories.update(site_topic or ["unclassified"])
        discovery_sources.add(source)
        if provider:
            discovery_sources.add(provider)
        analytics = (
            analytics_by_id.get(master_id, {}) if master_id is not None else {}
        )
        profile = _profile_values(analytics)
        country = profile["hypestat_country"]
        if isinstance(country, str):
            hypestat_countries.add(country)
        for item in profile["hypestat_backlink_countries"] or []:
            if isinstance(item, dict) and isinstance(item.get("country"), str):
                backlink_countries.add(item["country"])
        for item in profile["hypestat_audience_countries"] or []:
            name = _country_name(item)
            if name:
                audience_countries.add(name)

    return {
        "categories": sorted(categories),
        "discovery_sources": sorted(discovery_sources),
        "hypestat_countries": sorted(hypestat_countries),
        "backlink_countries": sorted(backlink_countries),
        "audience_countries": sorted(audience_countries),
    }
