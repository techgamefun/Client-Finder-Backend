import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import (
    DateTime,
    Integer,
    String,
    and_,
    cast,
    delete,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    get_db,
    require_platform_admin_context,
)
from app.config import settings
from app.database import Base
from app.master_database import get_master_session
from app.master_models import (
    MasterAhrefsMetric,
    MasterCorpusAnalysis,
    MasterCorpusWord,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsite,
    MasterWebsiteCrawl,
)
from app.models import (
    AuthRefreshSession,
    ConnectedGmailAccount,
    DiscoveryProviderJob,
    EmailCampaign,
    Organization,
    OrganizationMembership,
    PageSpeedScanJob,
    User,
    UserGmailAssignment,
    Website,
    WebsiteAhrefsDomainRatingJob,
    WebsiteClassificationJob,
    WebsiteCorpusAnalysisJob,
    WebsiteCrawlJob,
    WebsiteHypeStatFetchJob,
)
from app.schemas.platform_admin import (
    PlatformAdminJob,
    PlatformAdminOrganization,
    PlatformAdminPage,
    PlatformAdminSummary,
    PlatformAdminUser,
    PlatformAdminUserStatusUpdate,
    PlatformAdminWebsite,
    PlatformAdminWebsiteCreate,
    PlatformAdminWebsiteDeleteRequest,
    PlatformAdminWebsiteDeleteResult,
)
from app.services.normalization import normalize_domain
from app.services.websites.master_websites import (
    get_master_registry_analytics_by_ids,
)
from app.services.websites.website_registry import canonical_website_url
from app.tenant_context import TenantContext


router = APIRouter(prefix="/platform-admin", tags=["Platform administration"])
logger = logging.getLogger(__name__)
DatabaseSession = Annotated[Session, Depends(get_db)]
PlatformAdminContext = Annotated[
    TenantContext,
    Depends(require_platform_admin_context),
]

_JOB_TABLES = (
    ("crawler", WebsiteCrawlJob.__tablename__),
    ("pagespeed", PageSpeedScanJob.__tablename__),
    ("hypestat", WebsiteHypeStatFetchJob.__tablename__),
    ("ahrefs", WebsiteAhrefsDomainRatingJob.__tablename__),
    ("classification", WebsiteClassificationJob.__tablename__),
    ("corpus_analysis", WebsiteCorpusAnalysisJob.__tablename__),
    ("discovery_provider", DiscoveryProviderJob.__tablename__),
)
PlatformAdminWebsiteSortKey = Literal[
    "website",
    "keywords",
    "website_type",
    "content_rating",
    "content_tags",
    "site_topic",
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


def _ranked_master_crawls():
    return (
        select(
            MasterWebsiteCrawl.master_website_id.label("master_website_id"),
            MasterWebsiteCrawl.crawled_at.label("crawled_at"),
            func.row_number()
            .over(
                partition_by=MasterWebsiteCrawl.master_website_id,
                order_by=(
                    MasterWebsiteCrawl.crawled_at.desc(),
                    MasterWebsiteCrawl.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .subquery("ranked_master_crawls")
    )


def _ranked_master_ahrefs():
    return (
        select(
            MasterAhrefsMetric.master_website_id.label("master_website_id"),
            MasterAhrefsMetric.domain_rating.label("domain_rating"),
            func.row_number()
            .over(
                partition_by=MasterAhrefsMetric.master_website_id,
                order_by=(
                    MasterAhrefsMetric.fetched_at.desc(),
                    MasterAhrefsMetric.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .subquery("ranked_master_ahrefs")
    )


def _ranked_master_pagespeed(strategy: Literal["desktop", "mobile"]):
    return (
        select(
            MasterPageSpeedScan.master_website_id.label("master_website_id"),
            MasterPageSpeedScan.performance.label("performance"),
            MasterPageSpeedScan.accessibility.label("accessibility"),
            MasterPageSpeedScan.best_practices.label("best_practices"),
            MasterPageSpeedScan.seo.label("seo"),
            func.row_number()
            .over(
                partition_by=MasterPageSpeedScan.master_website_id,
                order_by=(
                    MasterPageSpeedScan.scanned_at.desc(),
                    MasterPageSpeedScan.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(MasterPageSpeedScan.strategy == strategy)
        .subquery(f"ranked_master_pagespeed_{strategy}")
    )


@router.get("/summary", response_model=PlatformAdminSummary)
def read_platform_summary(
    context: PlatformAdminContext,
    db: DatabaseSession,
) -> PlatformAdminSummary:
    connection = db.connection()
    organizations = Base.metadata.tables["organizations"]
    users = Base.metadata.tables["users"]
    websites = Website.__table__
    jobs = _job_union()

    totals = connection.execute(
        select(
            select(func.count()).select_from(organizations).scalar_subquery().label(
                "organization_count",
            ),
            select(func.count()).select_from(users).scalar_subquery().label(
                "user_count",
            ),
            select(func.count())
            .select_from(users)
            .where(users.c.is_active.is_(True))
            .scalar_subquery()
            .label("active_user_count"),
            select(func.count()).select_from(websites).scalar_subquery().label(
                "website_assignment_count",
            ),
            select(func.count()).select_from(jobs).scalar_subquery().label(
                "job_count",
            ),
        ),
    ).mappings().one()

    with get_master_session() as master_db:
        unique_website_count = master_db.scalar(
            select(func.count()).select_from(MasterWebsite),
        )

    job_status_counts = _job_status_counts(connection, jobs)
    return PlatformAdminSummary(
        **dict(totals),
        unique_website_count=unique_website_count or 0,
        job_status_counts=job_status_counts,
    )


@router.get(
    "/organizations",
    response_model=PlatformAdminPage[PlatformAdminOrganization],
)
def list_platform_organizations(
    context: PlatformAdminContext,
    db: DatabaseSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str, Query(max_length=200)] = "",
) -> PlatformAdminPage[PlatformAdminOrganization]:
    connection = db.connection()
    organizations = Base.metadata.tables["organizations"]
    memberships = Base.metadata.tables["organization_memberships"]
    websites = Website.__table__
    search_filter = (
        organizations.c.name.ilike(f"%{search.strip()}%")
        if search.strip()
        else None
    )
    statement = select(
        organizations.c.id,
        organizations.c.name,
        organizations.c.is_personal,
        organizations.c.created_at,
        select(func.count())
        .select_from(memberships)
        .where(
            memberships.c.organization_id == organizations.c.id,
            memberships.c.is_active.is_(True),
        )
        .scalar_subquery()
        .label("user_count"),
        select(func.count())
        .select_from(websites)
        .where(websites.c.organization_id == organizations.c.id)
        .scalar_subquery()
        .label("website_count"),
    )
    if search_filter is not None:
        statement = statement.where(search_filter)
    total_count = connection.execute(
        select(func.count()).select_from(statement.subquery()),
    ).scalar_one()
    rows = connection.execute(
        statement.order_by(organizations.c.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size),
    ).mappings()
    return PlatformAdminPage(
        items=[PlatformAdminOrganization(**row) for row in rows],
        total_count=total_count,
        page=page,
        page_size=page_size,
    )


@router.get("/users", response_model=PlatformAdminPage[PlatformAdminUser])
def list_platform_users(
    context: PlatformAdminContext,
    db: DatabaseSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str, Query(max_length=200)] = "",
) -> PlatformAdminPage[PlatformAdminUser]:
    connection = db.connection()
    users = User.__table__
    organizations = Base.metadata.tables["organizations"]
    statement = (
        select(
            users.c.id,
            users.c.email,
            users.c.first_name,
            users.c.last_name,
            users.c.role,
            users.c.is_active,
            users.c.is_platform_admin,
            users.c.created_at,
            users.c.organization_id,
            organizations.c.name.label("organization_name"),
        )
        .join(organizations, organizations.c.id == users.c.organization_id)
    )
    if search.strip():
        term = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                users.c.email.ilike(term),
                users.c.first_name.ilike(term),
                users.c.last_name.ilike(term),
                organizations.c.name.ilike(term),
            ),
        )
    total_count = connection.execute(
        select(func.count()).select_from(statement.subquery()),
    ).scalar_one()
    rows = connection.execute(
        statement.order_by(users.c.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size),
    ).mappings()
    allowlisted_emails = _platform_admin_emails()
    items = [
        PlatformAdminUser(
            **{
                **dict(row),
                "is_platform_admin": (
                    row["is_platform_admin"]
                    or row["email"].casefold() in allowlisted_emails
                ),
            },
        )
        for row in rows
    ]
    return PlatformAdminPage(
        items=items,
        total_count=total_count,
        page=page,
        page_size=page_size,
    )


@router.patch("/users/{user_id}/status", response_model=PlatformAdminUser)
def update_platform_user_status(
    user_id: UUID,
    payload: PlatformAdminUserStatusUpdate,
    context: PlatformAdminContext,
    db: DatabaseSession,
) -> PlatformAdminUser:
    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .execution_options(platform_admin_unscoped=True),
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )
    if user.id == context.user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot change your own account status.",
        )
    if _is_platform_admin(user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Platform administrator accounts cannot be deactivated.",
        )
    if user.is_active == payload.is_active:
        return _platform_admin_user_response(user, db)
    if user.is_active and not payload.is_active:
        _ensure_not_last_active_admin(user, db)
    user.is_active = payload.is_active
    user.auth_version += 1
    db.execute(
        delete(AuthRefreshSession).where(
            AuthRefreshSession.user_id == user.id,
        ),
    )
    db.commit()
    logger.info(
        "Platform administrator changed user active status.",
        extra={
            "actor_user_id": str(context.user_id),
            "target_user_id": str(user.id),
            "is_active": user.is_active,
        },
    )
    db.refresh(user)
    return _platform_admin_user_response(user, db)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_platform_user(
    user_id: UUID,
    context: PlatformAdminContext,
    db: DatabaseSession,
) -> None:
    user = db.scalar(
        select(User)
        .where(User.id == user_id)
        .execution_options(platform_admin_unscoped=True),
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )
    if user.id == context.user_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You cannot delete your own account.",
        )
    if _is_platform_admin(user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Platform administrator accounts cannot be deleted.",
        )
    if user.is_active:
        _ensure_not_last_active_admin(user, db)
    has_protected_references = any(
        db.scalar(statement) is not None
        for statement in (
            select(ConnectedGmailAccount.id)
            .where(ConnectedGmailAccount.owner_user_id == user.id)
            .limit(1)
            .execution_options(platform_admin_unscoped=True),
            select(UserGmailAssignment.id)
            .where(UserGmailAssignment.assigned_by == user.id)
            .limit(1)
            .execution_options(platform_admin_unscoped=True),
            select(EmailCampaign.id)
            .where(EmailCampaign.created_by == user.id)
            .limit(1)
            .execution_options(platform_admin_unscoped=True),
        )
    )
    if has_protected_references:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Reassign or delete this user's protected Gmail accounts and email campaigns before deleting the account.",
        )
    db.delete(user)
    db.commit()
    logger.info(
        "Platform administrator deleted a user.",
        extra={
            "actor_user_id": str(context.user_id),
            "target_user_id": str(user_id),
        },
    )


def _is_platform_admin(user: User) -> bool:
    return (
        user.is_platform_admin
        or user.email.casefold() in _platform_admin_emails()
    )


def _ensure_not_last_active_admin(user: User, db: Session) -> None:
    admin_organization_ids = db.scalars(
        select(OrganizationMembership.organization_id).where(
            OrganizationMembership.user_id == user.id,
            OrganizationMembership.role == "admin",
            OrganizationMembership.is_active.is_(True),
        ),
    )
    for organization_id in admin_organization_ids:
        other_active_admin_count = db.scalar(
            select(func.count(OrganizationMembership.id))
            .join(User, User.id == OrganizationMembership.user_id)
            .where(
                OrganizationMembership.organization_id == organization_id,
                OrganizationMembership.role == "admin",
                OrganizationMembership.is_active.is_(True),
                User.is_active.is_(True),
                User.id != user.id,
            )
            .execution_options(platform_admin_unscoped=True),
        )
        if not other_active_admin_count:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="The last active organization administrator cannot be deactivated or deleted.",
            )


def _platform_admin_user_response(
    user: User,
    db: Session,
) -> PlatformAdminUser:
    organization = db.get(Organization, user.organization_id)
    if organization is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The user's primary organization could not be found.",
        )
    return PlatformAdminUser(
        id=user.id,
        email=user.email,
        first_name=user.first_name,
        last_name=user.last_name,
        role=user.role,
        is_active=user.is_active,
        is_platform_admin=_is_platform_admin(user),
        created_at=user.created_at,
        organization_id=user.organization_id,
        organization_name=organization.name,
    )


@router.get(
    "/websites",
    response_model=PlatformAdminPage[PlatformAdminWebsite],
)
def list_platform_websites(
    context: PlatformAdminContext,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str, Query(max_length=200)] = "",
    page_type: Annotated[str | None, Query(max_length=64)] = None,
    content_rating: Literal[
        "ALL_AGES",
        "13_PLUS",
        "18_PLUS",
        "UNKNOWN",
    ]
    | None = None,
    content_tags: Annotated[list[str] | None, Query(max_length=100)] = None,
    category: Annotated[str | None, Query(max_length=100)] = None,
    language: Annotated[str | None, Query(max_length=35)] = None,
    tld_domain: Annotated[str, Query(max_length=63)] = "",
    minimum_monthly_visits: float | None = Query(default=None, ge=0),
    minimum_referring_domains: float | None = Query(default=None, ge=0),
    maximum_global_rank: float | None = Query(default=None, ge=1),
    minimum_ahrefs_domain_rating: float | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    maximum_ahrefs_domain_rating: float | None = Query(
        default=None,
        ge=0,
        le=100,
    ),
    pagespeed_strategy: Literal["desktop", "mobile"] | None = None,
    pagespeed_category: Literal[
        "performance",
        "accessibility",
        "best-practices",
        "seo",
    ]
    | None = None,
    minimum_pagespeed_score: int | None = Query(default=None, ge=0, le=100),
    maximum_pagespeed_score: int | None = Query(default=None, ge=0, le=100),
    hypestat_country: Annotated[str | None, Query(max_length=100)] = None,
    backlink_country: Annotated[str | None, Query(max_length=100)] = None,
    audience_country: Annotated[str | None, Query(max_length=100)] = None,
    sort_by: PlatformAdminWebsiteSortKey | None = None,
    sort_direction: Literal["ascending", "descending"] = "ascending",
) -> PlatformAdminPage[PlatformAdminWebsite]:
    if (
        minimum_ahrefs_domain_rating is not None
        and maximum_ahrefs_domain_rating is not None
        and minimum_ahrefs_domain_rating > maximum_ahrefs_domain_rating
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Minimum Ahrefs Domain Rating cannot exceed the maximum.",
        )
    if (
        minimum_pagespeed_score is not None
        and maximum_pagespeed_score is not None
        and minimum_pagespeed_score > maximum_pagespeed_score
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Minimum PageSpeed score cannot exceed the maximum.",
        )
    if (
        minimum_pagespeed_score is not None
        or maximum_pagespeed_score is not None
    ) and (pagespeed_strategy is None or pagespeed_category is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose a PageSpeed strategy and category when filtering by score.",
        )

    latest_crawls = _ranked_master_crawls()
    latest_ahrefs = _ranked_master_ahrefs()
    latest_desktop_pagespeed = _ranked_master_pagespeed("desktop")
    latest_mobile_pagespeed = _ranked_master_pagespeed("mobile")
    keyword_sort = (
        select(MasterCorpusWord.word)
        .join(
            MasterCorpusAnalysis,
            MasterCorpusAnalysis.master_website_id
            == MasterCorpusWord.master_website_id,
        )
        .join(
            latest_crawls,
            and_(
                latest_crawls.c.master_website_id
                == MasterCorpusAnalysis.master_website_id,
                latest_crawls.c.row_number == 1,
                MasterCorpusAnalysis.source_crawled_at
                == latest_crawls.c.crawled_at,
            ),
        )
        .where(
            MasterCorpusWord.master_website_id == MasterWebsite.id,
            MasterCorpusAnalysis.algorithm_version == 2,
        )
        .order_by(MasterCorpusWord.score.desc(), MasterCorpusWord.word)
        .limit(1)
        .scalar_subquery()
    )
    ahrefs_rating = func.coalesce(
        latest_ahrefs.c.domain_rating,
        MasterWebsite.ahrefs_domain_rating,
    )
    pagespeed_columns = {
        "desktop": latest_desktop_pagespeed.c,
        "mobile": latest_mobile_pagespeed.c,
    }
    pagespeed_sort_columns = {
        f"pagespeed_{strategy}_{category.replace('-', '_')}": (
            pagespeed_columns[strategy][category.replace("-", "_")]
        )
        for strategy in ("desktop", "mobile")
        for category in (
            "performance",
            "accessibility",
            "best-practices",
            "seo",
        )
    }
    sort_columns = {
        "website": MasterWebsite.domain,
        "keywords": keyword_sort,
        "website_type": MasterWebsite.page_type,
        "content_rating": MasterWebsite.content_rating,
        "content_tags": cast(MasterWebsite.content_tags, String),
        "site_topic": cast(MasterWebsite.site_topic, String),
        "language": MasterWebsite.language,
        "crawled_at": latest_crawls.c.crawled_at,
        "hypestat_monthly_visits": MasterHypeStatProfile.monthly_visits,
        "hypestat_referring_domains": MasterHypeStatProfile.referring_domains,
        "hypestat_global_rank": MasterHypeStatProfile.global_rank,
        "hypestat_country": MasterHypeStatProfile.country,
        "hypestat_backlink_countries": cast(
            MasterHypeStatProfile.backlink_countries,
            String,
        ),
        "hypestat_audience_countries": cast(
            MasterHypeStatProfile.audience_countries,
            String,
        ),
        "ahrefs_domain_rating": ahrefs_rating,
        **pagespeed_sort_columns,
    }
    with get_master_session() as master_db:
        statement = (
            select(MasterWebsite)
            .outerjoin(
                MasterHypeStatProfile,
                MasterHypeStatProfile.master_website_id == MasterWebsite.id,
            )
            .outerjoin(
                latest_crawls,
                and_(
                    latest_crawls.c.master_website_id == MasterWebsite.id,
                    latest_crawls.c.row_number == 1,
                ),
            )
            .outerjoin(
                latest_ahrefs,
                and_(
                    latest_ahrefs.c.master_website_id == MasterWebsite.id,
                    latest_ahrefs.c.row_number == 1,
                ),
            )
            .outerjoin(
                latest_desktop_pagespeed,
                and_(
                    latest_desktop_pagespeed.c.master_website_id
                    == MasterWebsite.id,
                    latest_desktop_pagespeed.c.row_number == 1,
                ),
            )
            .outerjoin(
                latest_mobile_pagespeed,
                and_(
                    latest_mobile_pagespeed.c.master_website_id
                    == MasterWebsite.id,
                    latest_mobile_pagespeed.c.row_number == 1,
                ),
            )
        )
        filters = []
        if search.strip():
            term = f"%{search.strip()}%"
            filters.append(
                or_(
                    MasterWebsite.domain.ilike(term),
                    MasterWebsite.website_url.ilike(term),
                ),
            )
        if page_type:
            filters.append(MasterWebsite.page_type == page_type)
        if content_rating:
            filters.append(MasterWebsite.content_rating == content_rating)
        if content_tags:
            tags = cast(MasterWebsite.content_tags, String)
            filters.extend(
                tags.ilike(f'%"{tag.strip()}"%')
                for tag in content_tags
                if tag.strip()
            )
        if category:
            filters.append(MasterWebsite.category.ilike(category.strip()))
        if language:
            filters.append(MasterWebsite.language.ilike(language.strip()))
        if tld_domain.strip():
            tld = tld_domain.strip().lstrip(".")
            filters.append(
                or_(
                    MasterWebsite.domain.ilike(f"%.{tld}"),
                    MasterWebsite.domain.ilike(tld),
                ),
            )
        if minimum_monthly_visits is not None:
            filters.append(
                MasterHypeStatProfile.monthly_visits
                >= minimum_monthly_visits,
            )
        if minimum_referring_domains is not None:
            filters.append(
                MasterHypeStatProfile.referring_domains
                >= minimum_referring_domains,
            )
        if maximum_global_rank is not None:
            filters.append(
                MasterHypeStatProfile.global_rank <= maximum_global_rank,
            )
        if minimum_ahrefs_domain_rating is not None:
            filters.append(ahrefs_rating >= minimum_ahrefs_domain_rating)
        if maximum_ahrefs_domain_rating is not None:
            filters.append(ahrefs_rating <= maximum_ahrefs_domain_rating)
        if hypestat_country and hypestat_country.strip():
            filters.append(
                MasterHypeStatProfile.country.ilike(
                    f"%{hypestat_country.strip()}%",
                ),
            )
        if backlink_country and backlink_country.strip():
            filters.append(
                cast(
                    MasterHypeStatProfile.backlink_countries,
                    String,
                ).ilike(f"%{backlink_country.strip()}%"),
            )
        if audience_country and audience_country.strip():
            filters.append(
                cast(
                    MasterHypeStatProfile.audience_countries,
                    String,
                ).ilike(f"%{audience_country.strip()}%"),
            )
        if minimum_pagespeed_score is not None or maximum_pagespeed_score is not None:
            if pagespeed_strategy is None or pagespeed_category is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Choose a PageSpeed strategy and category when filtering by score.",
                )
            column_name = pagespeed_category.replace("-", "_")
            score_column = pagespeed_columns[pagespeed_strategy][column_name]
            if minimum_pagespeed_score is not None:
                filters.append(score_column >= minimum_pagespeed_score)
            if maximum_pagespeed_score is not None:
                filters.append(score_column <= maximum_pagespeed_score)
        if filters:
            statement = statement.where(*filters)

        total_count = master_db.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery()),
        )
        if sort_by:
            sort_column = sort_columns[sort_by]
            ordering = (
                sort_column.desc().nulls_last()
                if sort_direction == "descending"
                else sort_column.asc().nulls_last()
            )
            statement = statement.order_by(
                ordering,
                MasterWebsite.domain.asc(),
                MasterWebsite.id.asc(),
            )
        else:
            statement = statement.order_by(
                MasterWebsite.created_at.desc(),
                MasterWebsite.id,
            )
        websites = master_db.scalars(
            statement.offset((page - 1) * page_size)
            .limit(page_size),
        ).all()
    analytics_by_website = get_master_registry_analytics_by_ids(
        website.id for website in websites
    )
    return PlatformAdminPage(
        items=[
            _platform_admin_website_response(
                website,
                analytics_by_website.get(website.id, {}),
            )
            for website in websites
        ],
        total_count=total_count or 0,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/websites",
    response_model=PlatformAdminWebsite,
    status_code=status.HTTP_201_CREATED,
)
def create_platform_website(
    payload: PlatformAdminWebsiteCreate,
    context: PlatformAdminContext,
) -> PlatformAdminWebsite:
    domain = normalize_domain(payload.website_url)
    if domain is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Enter a valid website URL or domain.",
        )

    website = MasterWebsite(
        domain=domain,
        website_url=canonical_website_url(payload.website_url),
    )
    with get_master_session() as master_db:
        if master_db.scalar(
            select(MasterWebsite.id).where(MasterWebsite.domain == domain),
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This website is already in the master registry.",
            )
        master_db.add(website)
        try:
            master_db.commit()
        except IntegrityError as exc:
            master_db.rollback()
            if master_db.scalar(
                select(MasterWebsite.id).where(MasterWebsite.domain == domain),
            ):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This website is already in the master registry.",
                ) from exc
            raise
        master_db.refresh(website)
    return PlatformAdminWebsite.model_validate(website)


@router.delete(
    "/websites",
    response_model=PlatformAdminWebsiteDeleteResult,
)
def delete_platform_websites(
    payload: PlatformAdminWebsiteDeleteRequest,
    context: PlatformAdminContext,
) -> PlatformAdminWebsiteDeleteResult:
    website_ids = set(payload.website_ids)
    with get_master_session() as master_db:
        master_db.execute(
            delete(MasterCorpusWord).where(
                MasterCorpusWord.master_website_id.in_(website_ids),
            ),
        )
        master_db.execute(
            delete(MasterCorpusAnalysis).where(
                MasterCorpusAnalysis.master_website_id.in_(website_ids),
            ),
        )
        for model in (
            MasterWebsiteCrawl,
            MasterPageSpeedScan,
            MasterHypeStatProfile,
            MasterAhrefsMetric,
        ):
            master_db.execute(
                delete(model).where(model.master_website_id.in_(website_ids)),
            )
        result = master_db.execute(
            delete(MasterWebsite).where(
                MasterWebsite.id.in_(website_ids),
            ),
        )
        master_db.commit()
    return PlatformAdminWebsiteDeleteResult(
        deleted_count=result.rowcount or 0,
    )


@router.get("/jobs", response_model=PlatformAdminPage[PlatformAdminJob])
def list_platform_jobs(
    context: PlatformAdminContext,
    db: DatabaseSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str, Query(max_length=200)] = "",
    status_filter: Annotated[str | None, Query(alias="status", max_length=32)] = None,
    job_type_filter: Annotated[
        Literal[
            "crawler",
            "pagespeed",
            "hypestat",
            "ahrefs",
            "classification",
            "corpus_analysis",
            "discovery_provider",
        ]
        | None,
        Query(alias="job_type"),
    ] = None,
) -> PlatformAdminPage[PlatformAdminJob]:
    connection = db.connection()
    jobs = _job_union()
    filters = []
    if search.strip():
        term = f"%{search.strip()}%"
        filters.append(
            or_(
                jobs.c.target.ilike(term),
                jobs.c.error.ilike(term),
                jobs.c.id.ilike(term),
            ),
        )
    if status_filter:
        filters.append(jobs.c.status == status_filter)
    if job_type_filter:
        filters.append(jobs.c.job_type == job_type_filter)
    filtered_jobs = select(jobs).where(*filters).subquery()
    total_count = connection.execute(
        select(func.count()).select_from(filtered_jobs),
    ).scalar_one()
    job_status_counts = _job_status_counts(
        connection,
        jobs,
        job_type=job_type_filter,
    )
    job_type_counts = _job_type_counts(connection, jobs)
    organizations = Base.metadata.tables["organizations"]
    rows = connection.execute(
        select(
            filtered_jobs,
            organizations.c.name.label("organization_name"),
        )
        .join(
            organizations,
            cast(organizations.c.id, String)
            == filtered_jobs.c.organization_id,
        )
        .order_by(filtered_jobs.c.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size),
    ).mappings()
    return PlatformAdminPage(
        items=[PlatformAdminJob(**row) for row in rows],
        total_count=total_count,
        page=page,
        page_size=page_size,
        status_counts=job_status_counts,
        type_counts=job_type_counts,
    )


def _job_union():
    selects = []
    for job_type, table_name in _JOB_TABLES:
        table = Base.metadata.tables[table_name]
        columns = table.c
        selects.append(
            select(
                cast(columns.id, String).label("id"),
                literal(job_type).label("job_type"),
                cast(columns.organization_id, String).label("organization_id"),
                cast(columns.status, String).label("status"),
                cast(_target_column(columns), String).label("target"),
                (
                    columns.attempts
                    if "attempts" in columns
                    else literal(0, type_=Integer)
                ).label("attempts"),
                cast(_column_or_null(columns, "error", String), String).label(
                    "error",
                ),
                _column_or_null(
                    columns,
                    "created_at",
                    DateTime(timezone=True),
                ).label("created_at"),
                _column_or_null(
                    columns,
                    "updated_at",
                    DateTime(timezone=True),
                ).label("updated_at"),
                _column_or_null(
                    columns,
                    "started_at",
                    DateTime(timezone=True),
                ).label("started_at"),
                _column_or_null(
                    columns,
                    "completed_at",
                    DateTime(timezone=True),
                ).label("completed_at"),
            )
        )
    return union_all(*selects).subquery("platform_jobs")


def _target_column(columns):
    for column_name in ("website_url", "external_task_id"):
        if column_name in columns:
            return columns[column_name]
    if "website_id" in columns:
        websites = Website.__table__
        return (
            select(websites.c.website_url)
            .where(websites.c.id == columns.website_id)
            .scalar_subquery()
        )
    return literal(None, type_=String)


def _column_or_null(columns, column_name: str, type_):
    if column_name in columns:
        return columns[column_name]
    return literal(None, type_=type_)


def _job_status_counts(
    connection,
    jobs,
    *,
    job_type: str | None = None,
) -> dict[str, int]:
    statement = select(jobs.c.status, func.count().label("count"))
    if job_type:
        statement = statement.where(jobs.c.job_type == job_type)
    rows = connection.execute(
        statement.group_by(jobs.c.status),
    ).all()
    return {status: count for status, count in rows}


def _job_type_counts(connection, jobs) -> dict[str, int]:
    rows = connection.execute(
        select(jobs.c.job_type, func.count().label("count"))
        .group_by(jobs.c.job_type),
    ).all()
    return {job_type: count for job_type, count in rows}


def _platform_admin_emails() -> set[str]:
    return {
        email.strip().casefold()
        for email in settings.platform_admin_emails.split(",")
        if email.strip()
    }


def _platform_admin_website_response(
    website: MasterWebsite,
    analytics: dict[str, object],
) -> PlatformAdminWebsite:
    record = PlatformAdminWebsite.model_validate(website).model_dump()
    hypestat = analytics.get("hypestat_summary")
    if not isinstance(hypestat, dict):
        hypestat = {}
    latest_crawl = analytics.get("latest_crawl")
    if not isinstance(latest_crawl, dict):
        latest_crawl = {}
    ahrefs = analytics.get("ahrefs")
    if not isinstance(ahrefs, dict):
        ahrefs = {}
    record.update(
        {
            "content_rating": analytics.get("content_rating"),
            "content_tags": analytics.get("content_tags") or [],
            "site_topic": analytics.get("site_topic") or [],
            "keywords": analytics.get("keywords") or [],
            "language": analytics.get("language"),
            "crawled_at": latest_crawl.get("crawled_at"),
            "hypestat_monthly_visits": hypestat.get("monthly_visits"),
            "hypestat_referring_domains": hypestat.get("referring_domains"),
            "hypestat_global_rank": hypestat.get("global_rank"),
            "hypestat_country": hypestat.get("country"),
            "hypestat_backlink_countries": (
                hypestat.get("backlink_countries") or []
            ),
            "hypestat_audience_countries": (
                hypestat.get("audience_countries") or []
            ),
            "ahrefs_domain_rating": ahrefs.get(
                "domain_rating",
                analytics.get("ahrefs_domain_rating"),
            ),
            "pagespeed_desktop": _platform_admin_pagespeed_scores(
                analytics.get("pagespeed_desktop"),
            ),
            "pagespeed_mobile": _platform_admin_pagespeed_scores(
                analytics.get("pagespeed_mobile"),
            ),
        },
    )
    return PlatformAdminWebsite.model_validate(record)


def _platform_admin_pagespeed_scores(
    value: object,
) -> dict[str, int | None] | None:
    if not isinstance(value, dict):
        return None
    scores = value.get("category_scores")
    if not isinstance(scores, dict):
        return None
    return {
        "performance": scores.get("performance"),
        "accessibility": scores.get("accessibility"),
        "best_practices": scores.get("best-practices"),
        "seo": scores.get("seo"),
    }
