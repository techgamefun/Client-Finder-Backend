from datetime import datetime
from typing import Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel, Field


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


class PlatformAdminJob(BaseModel):
    id: str
    job_type: str
    organization_id: str
    organization_name: str
    status: str
    target: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None


class PlatformAdminPage(BaseModel, Generic[T]):
    items: list[T]
    total_count: int
    page: int
    page_size: int
    status_counts: dict[str, int] = Field(default_factory=dict)
