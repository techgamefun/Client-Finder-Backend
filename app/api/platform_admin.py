from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import (
    DateTime,
    String,
    cast,
    func,
    literal,
    or_,
    select,
    union_all,
)
from sqlalchemy.orm import Session

from app.api.deps import (
    get_db,
    require_platform_admin_context,
)
from app.config import settings
from app.database import Base
from app.master_database import get_master_session
from app.master_models import MasterWebsite
from app.models import (
    DiscoveryProviderJob,
    PageSpeedScanJob,
    User,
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
)
from app.tenant_context import TenantContext


router = APIRouter(prefix="/platform-admin", tags=["Platform administration"])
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


@router.get("/jobs", response_model=PlatformAdminPage[PlatformAdminJob])
def list_platform_jobs(
    context: PlatformAdminContext,
    db: DatabaseSession,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 25,
    search: Annotated[str, Query(max_length=200)] = "",
    status_filter: Annotated[str | None, Query(alias="status", max_length=32)] = None,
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
    filtered_jobs = select(jobs).where(*filters).subquery()
    total_count = connection.execute(
        select(func.count()).select_from(filtered_jobs),
    ).scalar_one()
    job_status_counts = _job_status_counts(connection, jobs)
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


def _job_status_counts(connection, jobs) -> dict[str, int]:
    rows = connection.execute(
        select(jobs.c.status, func.count().label("count"))
        .group_by(jobs.c.status),
    ).all()
    return {status: count for status, count in rows}


def _platform_admin_emails() -> set[str]:
    return {
        email.strip().casefold()
        for email in settings.platform_admin_emails.split(",")
        if email.strip()
    }
