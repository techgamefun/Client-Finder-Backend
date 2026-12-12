from datetime import datetime
from typing import Generic, TypeVar
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    TypeAdapter,
    field_validator,
)


T = TypeVar("T")


class PlatformAdminSummary(BaseModel):
    organization_count: int
    user_count: int
    active_user_count: int
    website_assignment_count: int
    unique_website_count: int
    job_count: int
    job_status_counts: dict[str, int]


class PlatformAdminOrganization(BaseModel):
    id: UUID
    name: str
    is_personal: bool
    created_at: datetime
    user_count: int
    website_count: int


class PlatformAdminUser(BaseModel):
    id: UUID
    email: str
    first_name: str | None
    last_name: str | None
    role: str
    is_active: bool
    is_platform_admin: bool
    created_at: datetime
    organization_id: UUID
    organization_name: str


class PlatformAdminUserStatusUpdate(BaseModel):
    is_active: bool


class PlatformAdminJob(BaseModel):
    id: str
    job_type: str
    organization_id: str
    organization_name: str
    status: str
    target: str | None
    attempts: int
    error: str | None
    created_at: datetime
    updated_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None


class PlatformAdminWebsiteCreate(BaseModel):
    website_url: str = Field(min_length=1, max_length=2000)

    @field_validator("website_url")
    @classmethod
    def trim_website_url(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Website URL cannot be blank.")
        url = normalized if "://" in normalized else f"https://{normalized}"
        return str(TypeAdapter(HttpUrl).validate_python(url))


class PlatformAdminWebsiteDeleteRequest(BaseModel):
    website_ids: list[UUID] = Field(min_length=1, max_length=500)


class PlatformAdminWebsiteDeleteResult(BaseModel):
    deleted_count: int


class PlatformAdminWebsiteCountryDomains(BaseModel):
    country: str
    domains: int


class PlatformAdminPageSpeedScores(BaseModel):
    performance: int | None
    accessibility: int | None
    best_practices: int | None
    seo: int | None


class PlatformAdminWebsite(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    domain: str
    website_url: str
    category: str | None
    page_type: str | None
    content_rating: str | None = None
    content_tags: list[str] = Field(default_factory=list)
    site_topic: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    language: str | None = None
    crawled_at: datetime | None = None
    hypestat_monthly_visits: int | None = None
    hypestat_referring_domains: int | None = None
    hypestat_global_rank: int | None = None
    hypestat_country: str | None = None
    hypestat_backlink_countries: list[
        PlatformAdminWebsiteCountryDomains
    ] = Field(default_factory=list)
    hypestat_audience_countries: list[str] = Field(default_factory=list)
    ahrefs_domain_rating: float | None = None
    pagespeed_desktop: PlatformAdminPageSpeedScores | None = None
    pagespeed_mobile: PlatformAdminPageSpeedScores | None = None
    created_at: datetime
    updated_at: datetime


class PlatformAdminPage(BaseModel, Generic[T]):
    items: list[T]
    total_count: int
    page: int
    page_size: int
    status_counts: dict[str, int] = Field(default_factory=dict)
    type_counts: dict[str, int] = Field(default_factory=dict)
