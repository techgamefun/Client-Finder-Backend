from app.models._base import *


website_search_keywords = Table(
    "website_search_keywords",
    Base.metadata,
    Column(
        "website_id",
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "search_keyword_id",
        Uuid(as_uuid=True),
        ForeignKey("search_keywords.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


website_group_websites = Table(
    "website_group_websites",
    Base.metadata,
    Column(
        "website_group_id",
        Uuid(as_uuid=True),
        ForeignKey("website_groups.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "website_id",
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class Contact(TenantOwnedMixin, Base):
    __tablename__ = "contacts"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )

    name: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[str | None] = mapped_column(String(150))
    business_email: Mapped[str | None] = mapped_column(String(320))
    business_phone: Mapped[str | None] = mapped_column(String(50))

    is_publicly_listed: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
        server_default="false",
        nullable=False,
    )

    website: Mapped["Website"] = relationship(
        back_populates="contacts",
    )

    __table_args__ = (
        Index(
            "ix_contacts_website_organization",
            "website_id",
            "organization_id",
        ),
    )


class WebsiteCorpusAnalysisJob(TenantOwnedMixin, Base):
    __tablename__ = "website_corpus_analysis_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_crawled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    website: Mapped["Website"] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "website_id",
            "source_crawled_at",
            name="uq_website_corpus_analysis_jobs_website_crawl",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_website_corpus_analysis_jobs_status_allowed",
        ),
        Index(
            "ix_website_corpus_analysis_jobs_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_website_corpus_analysis_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_corpus_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_website_corpus_analysis_jobs_website_created_at",
            "website_id",
            "created_at",
        ),
    )


class Website(TenantOwnedMixin, Base):
    __tablename__ = "websites"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_url: Mapped[str] = mapped_column(
        String(2000),
        nullable=False,
    )
    domain: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    tld_domain: Mapped[str] = mapped_column(
        String(63),
        nullable=False,
        default="",
        server_default="",
    )
    master_website_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        index=True,
    )
    business_name: Mapped[str | None] = mapped_column(String(200))
    industry: Mapped[str | None] = mapped_column(String(150))
    city: Mapped[str | None] = mapped_column(String(100))
    state: Mapped[str | None] = mapped_column(String(100))
    software_need: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    lead_score: Mapped[int | None] = mapped_column(Integer)
    last_email_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    domain_resolution_needed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    favicon_url: Mapped[str | None] = mapped_column(String(2000))
    crawl_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
    )
    category: Mapped[str | None] = mapped_column(String(64))
    page_type: Mapped[str | None] = mapped_column(String(64))
    classification_manual: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    content_rating: Mapped[str | None] = mapped_column(String(16))
    content_tags: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    content_classification_manual: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    site_topic: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    language: Mapped[str | None] = mapped_column(String(35))
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="new",
        server_default="new",
    )
    discovery_source: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="manual",
        server_default="manual",
    )
    discovery_provider: Mapped[str | None] = mapped_column(String(32))
    ahrefs_domain_rating: Mapped[float | None] = mapped_column(Float)
    ahrefs_domain_rating_license_url: Mapped[str | None] = mapped_column(
        String(2048),
    )
    ahrefs_domain_rating_fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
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

    created_by_user: Mapped["User | None"] = relationship(
        foreign_keys="Website.created_by_user_id",
    )
    search_keywords: Mapped[list[SearchKeyword]] = relationship(
        secondary=website_search_keywords,
        back_populates="websites",
        order_by="desc(SearchKeyword.searched_at)",
    )
    contacts: Mapped[list[Contact]] = relationship(
        back_populates="website",
        cascade="all, delete-orphan",
        order_by="Contact.id",
    )
    website_groups: Mapped[list["WebsiteGroup"]] = relationship(
        secondary=website_group_websites,
        back_populates="websites",
    )
    services: Mapped[list["WebsiteService"]] = relationship(
        back_populates="website",
        cascade="all, delete-orphan",
        order_by="(WebsiteService.created_at, WebsiteService.id)",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "domain",
            name="uq_websites_organization_domain",
        ),
        CheckConstraint(
            "status IN ('new', 'checked', 'qualified', 'contacted', "
            "'converted', 'disqualified', 'needs_review')",
            name="ck_websites_status_allowed",
        ),
        CheckConstraint(
            "content_rating IS NULL OR content_rating IN "
            "('ALL_AGES', '13_PLUS', '18_PLUS', 'UNKNOWN')",
            name="ck_websites_content_rating_allowed",
        ),
        Index("ix_websites_page_type", "page_type"),
        Index("ix_websites_created_at", "created_at"),
        Index(
            "ix_websites_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_websites_org_created_at_id",
            "organization_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_websites_organization_tld_domain",
            "organization_id",
            "tld_domain",
        ),
    )


class WebsiteAnalyticsIndex(Base):
    __tablename__ = "website_analytics_indexes"

    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        primary_key=True,
    )
    organization_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        index=True,
    )
    monthly_visits: Mapped[int | None] = mapped_column(Integer)
    referring_domains: Mapped[int | None] = mapped_column(Integer)
    global_rank: Mapped[int | None] = mapped_column(Integer)
    country: Mapped[str | None] = mapped_column(String(100))
    backlink_countries: Mapped[list[Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    audience_countries: Mapped[list[Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql")
    )
    ahrefs_domain_rating: Mapped[float | None] = mapped_column(Float)
    latest_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    corpus_words: Mapped[list[Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=list,
        server_default="[]",
    )
    primary_keyword: Mapped[str | None] = mapped_column(String(255))
    corpus_algorithm_version: Mapped[int | None] = mapped_column(Integer)
    corpus_source_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    corpus_computed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    pagespeed_desktop_performance: Mapped[int | None] = mapped_column(Integer)
    pagespeed_desktop_accessibility: Mapped[int | None] = mapped_column(Integer)
    pagespeed_desktop_best_practices: Mapped[int | None] = mapped_column(Integer)
    pagespeed_desktop_seo: Mapped[int | None] = mapped_column(Integer)
    pagespeed_mobile_performance: Mapped[int | None] = mapped_column(Integer)
    pagespeed_mobile_accessibility: Mapped[int | None] = mapped_column(Integer)
    pagespeed_mobile_best_practices: Mapped[int | None] = mapped_column(Integer)
    pagespeed_mobile_seo: Mapped[int | None] = mapped_column(Integer)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    __table_args__ = (
        Index(
            "ix_website_analytics_indexes_org_monthly_visits",
            "organization_id",
            "monthly_visits",
        ),
        Index(
            "ix_website_analytics_indexes_org_referring_domains",
            "organization_id",
            "referring_domains",
        ),
        Index(
            "ix_website_analytics_indexes_org_global_rank",
            "organization_id",
            "global_rank",
        ),
        Index(
            "ix_website_analytics_indexes_org_country",
            "organization_id",
            "country",
        ),
        Index(
            "ix_website_analytics_indexes_org_ahrefs_rating",
            "organization_id",
            "ahrefs_domain_rating",
        ),
        Index(
            "ix_website_analytics_indexes_org_primary_keyword",
            "organization_id",
            "primary_keyword",
        ),
        Index(
            "ix_website_analytics_indexes_org_pagespeed_desktop",
            "organization_id",
            "pagespeed_desktop_performance",
        ),
        Index(
            "ix_website_analytics_indexes_org_pagespeed_mobile",
            "organization_id",
            "pagespeed_mobile_performance",
        ),
    )


class ServiceType(Base):
    __tablename__ = "service_types"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    normalized_name: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    website_services: Mapped[list["WebsiteService"]] = relationship(
        back_populates="service_type",
    )

    __table_args__ = (
        UniqueConstraint(
            "normalized_name",
            name="uq_service_types_normalized_name",
        ),
        CheckConstraint(
            "length(name) > 0 AND length(normalized_name) > 0",
            name="ck_service_types_name_nonempty",
        ),
    )


class WebsiteService(Base):
    __tablename__ = "website_services"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    service_type_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("service_types.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    currency_code: Mapped[str | None] = mapped_column(String(3))
    price_basis: Mapped[str | None] = mapped_column(String(32))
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

    website: Mapped[Website] = relationship(back_populates="services")
    service_type: Mapped[ServiceType] = relationship(
        back_populates="website_services",
    )

    __table_args__ = (
        CheckConstraint(
            "direction IN ('offers', 'seeks')",
            name="ck_website_services_direction",
        ),
        CheckConstraint(
            "amount IS NULL OR amount >= 0",
            name="ck_website_services_amount_nonnegative",
        ),
        CheckConstraint(
            "(amount IS NULL AND currency_code IS NULL) OR "
            "(amount IS NOT NULL AND currency_code IS NOT NULL)",
            name="ck_website_services_amount_currency_pair",
        ),
        CheckConstraint(
            "currency_code IS NULL OR length(currency_code) = 3",
            name="ck_website_services_currency_code_length",
        ),
        CheckConstraint(
            "price_basis IS NULL OR (amount IS NOT NULL AND price_basis IN "
            "('hourly', 'per_project', 'monthly', 'yearly', 'per_unit', "
            "'one_time'))",
            name="ck_website_services_price_basis",
        ),
    )


class WebsiteClassificationJob(TenantOwnedMixin, Base):
    __tablename__ = "website_classification_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_crawl_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
    )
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    website: Mapped[Website] = relationship()

    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_website_classification_jobs_status_allowed",
        ),
        Index(
            "ix_website_classification_jobs_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_website_classification_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_classification_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_website_classification_jobs_website_created_at",
            "website_id",
            "created_at",
        ),
        Index(
            "uq_website_classification_jobs_active_source",
            "website_id",
            "source_crawl_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
            sqlite_where=text("status IN ('queued', 'running')"),
        ),
    )


class WebsiteAnalyticsSnapshot(Base):
    __tablename__ = "website_analytics_snapshots"

    organization_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("organizations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    refresh_requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )


class WebsiteGroup(TenantOwnedMixin, Base):
    __tablename__ = "website_groups"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    websites: Mapped[list[Website]] = relationship(
        secondary=website_group_websites,
        back_populates="website_groups",
    )

    __table_args__ = (
        Index(
            "ix_website_groups_organization_created_at",
            "organization_id",
            "created_at",
        ),
    )


class WebsiteHypeStatFetchJob(TenantOwnedMixin, Base):
    __tablename__ = "website_hypestat_fetch_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    website: Mapped[Website] = relationship()

    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_website_hypestat_fetch_jobs_status_allowed",
        ),
        Index(
            "ix_website_hypestat_fetch_jobs_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_website_hypestat_fetch_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_hypestat_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_website_hypestat_fetch_jobs_website_created_at",
            "website_id",
            "created_at",
        ),
    )


class WebsiteAhrefsUsage(TenantOwnedMixin, Base):
    __tablename__ = "website_ahrefs_usage"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )
    units_used: Mapped[int | None] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    __table_args__ = (
        Index(
            "ix_website_ahrefs_usage_org_user_fetched_at",
            "organization_id",
            "created_by_user_id",
            "fetched_at",
        ),
    )


class WebsiteAhrefsDomainRatingJob(TenantOwnedMixin, Base):
    __tablename__ = "website_ahrefs_domain_rating_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("websites.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_crawled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    website: Mapped[Website] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "website_id",
            "source_crawled_at",
            name="uq_website_ahrefs_domain_rating_jobs_website_crawl",
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed', 'skipped')",
            name="ck_website_ahrefs_domain_rating_jobs_status_allowed",
        ),
        Index(
            "ix_website_ahrefs_domain_rating_jobs_status_created_at",
            "status",
            "created_at",
        ),
        Index(
            "ix_website_ahrefs_domain_rating_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_ahrefs_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_website_ahrefs_domain_rating_jobs_website_created_at",
            "website_id",
            "created_at",
        ),
    )


class WebsiteCrawlJob(TenantOwnedMixin, Base):
    __tablename__ = "website_crawl_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="queued",
        server_default="queued",
        index=True,
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    error: Mapped[str | None] = mapped_column(Text)
    crawl_id: Mapped[UUID | None] = mapped_column(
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
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "ix_website_crawl_jobs_organization_created_at",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_website_crawl_jobs_organization_completed_at",
            "organization_id",
            "completed_at",
        ),
        Index(
            "ix_crawl_jobs_org_status_created_at",
            "organization_id",
            "status",
            "created_at",
            "id",
        ),
        Index(
            "ix_website_crawl_jobs_queued_created_at",
            "created_at",
            postgresql_where=text("status = 'queued'"),
            sqlite_where=text("status = 'queued'"),
        ),
    )


class WebsiteCrawlBatchImport(TenantOwnedMixin, Base):
    __tablename__ = "website_crawl_batch_imports"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    website_urls: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        deferred=True,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="queued",
        server_default="queued",
        index=True,
    )
    total_urls: Mapped[int] = mapped_column(Integer, nullable=False)
    unique_url_count: Mapped[int] = mapped_column(Integer, nullable=False)
    processed_url_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    duplicate_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    queued_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    excluded_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    next_url_index: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    excluded_details: Mapped[list[dict[str, str]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )
    error: Mapped[str | None] = mapped_column(Text)
    group_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("website_groups.id", ondelete="SET NULL"),
        index=True,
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
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "ix_website_crawl_batch_imports_organization_created_at",
            "organization_id",
            "created_at",
        ),
    )


class WebsiteCrawlBatchImportUrl(Base):
    __tablename__ = "website_crawl_batch_import_urls"

    import_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "website_crawl_batch_imports.id",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    url_index: Mapped[int] = mapped_column(Integer, primary_key=True)
    website_url: Mapped[str] = mapped_column(Text, nullable=False)


class WebsiteCrawlBatchImportChunk(Base):
    __tablename__ = "website_crawl_batch_import_chunks"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    import_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "website_crawl_batch_imports.id",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    start_url_index: Mapped[int] = mapped_column(Integer, nullable=False)
    end_url_index: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="queued",
        server_default="queued",
    )
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )

    __table_args__ = (
        UniqueConstraint(
            "import_id",
            "start_url_index",
            name="uq_website_crawl_batch_import_chunks_import_start",
        ),
        Index(
            "ix_website_crawl_batch_import_chunks_status_lease",
            "status",
            "lease_expires_at",
        ),
        Index(
            "ix_website_crawl_batch_import_chunks_import_start",
            "import_id",
            "start_url_index",
        ),
    )


class ExcludedDomain(TenantOwnedMixin, Base):
    __tablename__ = "excluded_domains"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="user",
        server_default="user",
    )
    failure_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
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

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "domain",
            name="uq_excluded_domains_organization_domain",
        ),
        CheckConstraint(
            "reason IN ('Big Tech / Social', 'Manual Exclusion', "
            "'Unreachable', 'Blocked (403/429)')",
            name="ck_excluded_domains_reason_allowed",
        ),
        CheckConstraint(
            "source IN ('system_preset', 'user', 'auto_crawler')",
            name="ck_excluded_domains_source_allowed",
        ),
        CheckConstraint(
            "failure_count >= 0",
            name="ck_excluded_domains_failure_count_nonnegative",
        ),
    )


class CrawlerDomainFailure(TenantOwnedMixin, Base):
    __tablename__ = "crawler_domain_failures"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    failure_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    last_error: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "domain",
            name="uq_crawler_domain_failures_organization_domain",
        ),
    )
