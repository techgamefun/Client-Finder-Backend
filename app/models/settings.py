from app.models._base import *


class ApplicationSettings(TenantOwnedMixin, Base):
    __tablename__ = "application_settings"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        autoincrement=True,
    )
    hypestat_auto_fetch_enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )
    selected_discovery_tools: Mapped[list[str] | None] = mapped_column(JSON)
    tavily_default_search_depth: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="basic",
        server_default="basic",
    )
    tavily_default_country: Mapped[str | None] = mapped_column(String(100))
    tavily_default_exclude_domains: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    octoparse_template: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    crawl_max_pages: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=6,
        server_default="6",
    )
    crawl_max_depth: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=2,
        server_default="2",
    )
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            name="uq_application_settings_organization",
        ),
    )


class PageSpeedScanJob(TenantOwnedMixin, Base):
    __tablename__ = "pagespeed_scan_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "websites.id",
            ondelete="CASCADE",
            name="fk_pagespeed_scan_jobs_website_id_websites",
        ),
        nullable=False,
    )
    website_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    strategy: Mapped[str] = mapped_column(String(10), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="queued",
        server_default="queued",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    error: Mapped[str | None] = mapped_column(Text)
    scan_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    website: Mapped["Website"] = relationship()
    __table_args__ = (
        Index(
            "ix_pagespeed_scan_jobs_status",
            "status",
            "created_at",
        ),
        Index(
            "ix_pagespeed_scan_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_pagespeed_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_pagespeed_scan_jobs_website_created_at",
            "website_id",
            "created_at",
        ),
    )
