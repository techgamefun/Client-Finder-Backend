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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, selectinload

from app.models import (
    Contact,
    ConnectedGmailAccount,
    EmailCampaignDelivery,
    EmailCampaignRecipient,
    ExcludedDomain,
    ServiceType,
    Website,
    WebsiteAnalyticsIndex,
    WebsiteGroup,
    WebsiteService,
)
from app.services.websites.master_websites import get_master_analytics_by_ids

WebsiteSortKey = Literal[
    "website",
    "tld_domain",
    "emails",
    "keywords",
    "website_type",
    "content_rating",
    "content_tags",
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
    content_rating: str | None,
    content_tags: list[str],
    category: str | None,
    language: str | None,
    discovery_source: str | None,
    tld_domain: str,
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
    if content_rating:
        conditions.append(Website.content_rating == content_rating)
    for content_tag in content_tags:
        conditions.append(_array_has_string(db, Website.content_tags, content_tag))
    if category == "unclassified":
        conditions.append(func.json_array_length(Website.site_topic) == 0)
    elif category:
        conditions.append(_array_has_string(db, Website.site_topic, category))
    if language:
        conditions.append(
            func.lower(func.trim(func.coalesce(Website.language, "")))
            == language.strip().casefold()
        )
    if discovery_source:
        conditions.append(
            or_(
                Website.discovery_source == discovery_source,
                Website.discovery_provider == discovery_source,
            )
        )
    if tld_domain:
        normalized_tld = tld_domain.strip().lstrip(".").casefold()
        conditions.append(Website.tld_domain == normalized_tld)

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
        "tld_domain": Website.tld_domain,
        "website_type": Website.page_type,
        "content_rating": Website.content_rating,
        "content_tags": cast(Website.content_tags, String),
        "site_topic": cast(Website.site_topic, String),
        "language": Website.language,
    }.get(sort_by)


def _analytics_sort_column(sort_by: WebsiteSortKey):
    if sort_by == "keywords":
        return (
            select(WebsiteAnalyticsIndex.primary_keyword)
            .where(WebsiteAnalyticsIndex.website_id == Website.id)
            .correlate(Website)
            .scalar_subquery()
        )
    columns = {
        "crawled_at": WebsiteAnalyticsIndex.latest_crawled_at,
        "hypestat_monthly_visits": WebsiteAnalyticsIndex.monthly_visits,
        "hypestat_referring_domains": WebsiteAnalyticsIndex.referring_domains,
        "hypestat_global_rank": WebsiteAnalyticsIndex.global_rank,
        "hypestat_country": WebsiteAnalyticsIndex.country,
        "hypestat_backlink_countries": cast(
            WebsiteAnalyticsIndex.backlink_countries,
            String,
        ),
        "hypestat_audience_countries": cast(
            WebsiteAnalyticsIndex.audience_countries,
            String,
        ),
        "ahrefs_domain_rating": WebsiteAnalyticsIndex.ahrefs_domain_rating,
    }
    if sort_by.startswith("pagespeed_"):
        return getattr(
            WebsiteAnalyticsIndex,
            sort_by.replace("pagespeed_", "pagespeed_"),
        )
    return columns.get(sort_by)


def _json_array_contains_country(
    db: Session,
    column,
    value: str,
    *,
    object_key: str | None,
) -> Any:
    if db.get_bind().dialect.name == "sqlite":
        elements = func.json_each(column).table_valued("value")
        if object_key is None:
            return exists(
                select(literal(1))
                .select_from(elements)
                .where(elements.c.value == value)
            )
        return exists(
            select(literal(1))
            .select_from(elements)
            .where(
                func.json_extract(elements.c.value, f"$.{object_key}") == value
            )
        )

    elements = func.jsonb_array_elements(column).table_valued("value")
    if object_key is None:
        return exists(
            select(literal(1))
            .select_from(elements)
            .where(cast(elements.c.value, JSONB).as_string() == value)
        )
    return exists(
        select(literal(1))
        .select_from(elements)
        .where(
            cast(elements.c.value, JSONB)[object_key].as_string() == value
        )
    )


def _analytics_filter_conditions(
    db: Session,
    *,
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
) -> list[Any]:
    conditions: list[Any] = []
    if minimum_monthly_visits is not None:
        conditions.append(
            WebsiteAnalyticsIndex.monthly_visits >= minimum_monthly_visits
        )
    if minimum_referring_domains is not None:
        conditions.append(
            WebsiteAnalyticsIndex.referring_domains >= minimum_referring_domains
        )
    if maximum_global_rank is not None:
        conditions.append(
            WebsiteAnalyticsIndex.global_rank <= maximum_global_rank
        )
    if minimum_pagespeed_score is not None or maximum_pagespeed_score is not None:
        score_column = getattr(
            WebsiteAnalyticsIndex,
            f"pagespeed_{pagespeed_strategy or 'desktop'}_{(pagespeed_category or 'performance').replace('-', '_')}",
        )
        if minimum_pagespeed_score is not None:
            conditions.append(score_column >= minimum_pagespeed_score)
        if maximum_pagespeed_score is not None:
            conditions.append(score_column <= maximum_pagespeed_score)
    if minimum_ahrefs_domain_rating is not None:
        conditions.append(
            WebsiteAnalyticsIndex.ahrefs_domain_rating
            >= minimum_ahrefs_domain_rating
        )
    if maximum_ahrefs_domain_rating is not None:
        conditions.append(
            WebsiteAnalyticsIndex.ahrefs_domain_rating
            <= maximum_ahrefs_domain_rating
        )
    if hypestat_country:
        conditions.append(WebsiteAnalyticsIndex.country == hypestat_country)
    if backlink_country:
        conditions.append(
            _json_array_contains_country(
                db,
                WebsiteAnalyticsIndex.backlink_countries,
                backlink_country,
                object_key="country",
            )
        )
    if audience_country:
        conditions.append(
            _json_array_contains_country(
                db,
                WebsiteAnalyticsIndex.audience_countries,
                audience_country,
                object_key=None,
            )
            | _json_array_contains_country(
                db,
                WebsiteAnalyticsIndex.audience_countries,
                audience_country,
                object_key="country",
            )
        )
    return conditions


def _search_conditions(search: str) -> list[Any]:
    normalized_search = search.strip().casefold()
    if not normalized_search:
        return []
    pattern = f"%{normalized_search}%"
    return [
        or_(
            func.lower(Website.website_url).contains(pattern),
            func.lower(Website.domain).contains(pattern),
            func.lower(Website.tld_domain).contains(pattern),
            func.lower(func.coalesce(Website.category, "")).contains(pattern),
            func.lower(func.coalesce(Website.page_type, "")).contains(pattern),
            func.lower(func.coalesce(Website.content_rating, "")).contains(pattern),
            func.lower(cast(Website.content_tags, String)).contains(pattern),
            func.lower(cast(Website.site_topic, String)).contains(pattern),
            func.lower(func.coalesce(Website.language, "")).contains(pattern),
            func.lower(Website.discovery_source).contains(pattern),
            func.lower(func.coalesce(Website.discovery_provider, "")).contains(
                pattern
            ),
            func.lower(Website.status).contains(pattern),
            func.lower(func.coalesce(WebsiteAnalyticsIndex.country, "")).contains(
                pattern
            ),
            func.lower(
                cast(WebsiteAnalyticsIndex.backlink_countries, String)
            ).contains(pattern),
            func.lower(
                cast(WebsiteAnalyticsIndex.audience_countries, String)
            ).contains(pattern),
        )
    ]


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
    content_rating: str | None,
    content_tags: list[str],
    category: str | None,
    language: str | None,
    discovery_source: str | None,
    tld_domain: str,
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
        content_rating=content_rating,
        content_tags=content_tags,
        category=category,
        language=language,
        discovery_source=discovery_source,
        tld_domain=tld_domain,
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

    analytics_required = (
        bool(search.strip())
        or sort_by in {
            "crawled_at",
            "hypestat_monthly_visits",
            "hypestat_referring_domains",
            "hypestat_global_rank",
            "hypestat_country",
            "hypestat_backlink_countries",
            "hypestat_audience_countries",
            "ahrefs_domain_rating",
        }
        or (sort_by is not None and sort_by.startswith("pagespeed_"))
        or any(
            value is not None
            for value in master_filter_values
        )
    )
    query = select(Website).options(*page_load_options)
    if analytics_required:
        query = query.outerjoin(
            WebsiteAnalyticsIndex,
            WebsiteAnalyticsIndex.website_id == Website.id,
        )
    query = query.where(*conditions)
    query = query.where(
        *_analytics_filter_conditions(
            db,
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
        )
    )
    query = query.where(*_search_conditions(search))

    total_count: int | None = None
    if include_counts:
        count_query = select(func.count(Website.id))
        if analytics_required:
            count_query = count_query.select_from(Website).outerjoin(
                WebsiteAnalyticsIndex,
                WebsiteAnalyticsIndex.website_id == Website.id,
            )
        else:
            count_query = count_query.select_from(Website)
        count_query = count_query.where(*conditions)
        count_query = count_query.where(
            *_analytics_filter_conditions(
                db,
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
            )
        )
        count_query = count_query.where(*_search_conditions(search))
        total_count = db.scalar(count_query) or 0
        last_offset = max(0, ((total_count - 1) // limit) * limit)
        offset = min(offset, last_offset)

    if sort_by is None:
        query = query.order_by(Website.created_at.desc(), Website.id.desc())
    else:
        analytics_sort = _analytics_sort_column(sort_by)
        tenant_sort = _tenant_sort_column(sort_by)
        sort_column = analytics_sort if analytics_sort is not None else tenant_sort
        if sort_column is None:
            raise ValueError(f"Unsupported website sort key: {sort_by}")
        sort_direction_expression = (
            sort_column.desc() if sort_direction == "descending" else sort_column.asc()
        )
        query = query.order_by(
            case((sort_column.is_(None), 1), else_=0).asc(),
            sort_direction_expression,
            Website.id.desc(),
        )

    page_websites = db.scalars(query.offset(offset).limit(limit + 1)).all()
    has_more = len(page_websites) > limit
    page_websites = page_websites[:limit]
    return (
        page_websites,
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
            Website.content_tags,
            Website.discovery_source,
            Website.discovery_provider,
            Website.tld_domain,
            Website.language,
            Website.master_website_id,
        )
        .where(
            Website.crawl_id.is_not(None),
            _website_is_not_excluded(),
        )
    ).all()
    analytics_by_id = get_master_analytics_by_ids(
        master_id
        for *_, master_id in rows
        if master_id is not None
    )
    categories: set[str] = set()
    content_tags: set[str] = set()
    discovery_sources: set[str] = set()
    tld_domains: set[str] = set()
    hypestat_countries: set[str] = set()
    backlink_countries: set[str] = set()
    audience_countries: set[str] = set()
    languages: set[str] = set()
    for (
        _,
        site_topic,
        tags,
        source,
        provider,
        tld_domain,
        language,
        master_id,
    ) in rows:
        categories.update(site_topic or ["unclassified"])
        content_tags.update(tags or [])
        discovery_sources.add(source)
        if provider:
            discovery_sources.add(provider)
        if tld_domain:
            tld_domains.add(tld_domain)
        if language and language.strip():
            languages.add(language.strip())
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
        "content_tags": sorted(content_tags),
        "discovery_sources": sorted(discovery_sources),
        "tld_domains": sorted(tld_domains),
        "languages": sorted(languages, key=str.casefold),
        "hypestat_countries": sorted(hypestat_countries),
        "backlink_countries": sorted(backlink_countries),
        "audience_countries": sorted(audience_countries),
    }
