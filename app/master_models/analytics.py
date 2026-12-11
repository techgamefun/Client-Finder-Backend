from app.master_models._base import *


class MasterPageSpeedScan(MasterBase):
    __tablename__ = "master_pagespeed_scans"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_websites.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    website_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    strategy: Mapped[str] = mapped_column(String(10), nullable=False)
    performance: Mapped[int | None] = mapped_column(Integer)
    accessibility: Mapped[int | None] = mapped_column(Integer)
    best_practices: Mapped[int | None] = mapped_column(Integer)
    seo: Mapped[int | None] = mapped_column(Integer)
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class MasterHypeStatProfile(MasterBase):
    __tablename__ = "master_hypestat_profiles"

    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_websites.id", ondelete="CASCADE"),
        primary_key=True,
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    monthly_visits: Mapped[int | None] = mapped_column(Integer)
    referring_domains: Mapped[int | None] = mapped_column(Integer)
    global_rank: Mapped[int | None] = mapped_column(Integer)
    country: Mapped[str | None] = mapped_column(String(100))
    backlink_countries: Mapped[list[dict[str, Any]] | None] = mapped_column(
        json_type,
    )
    audience_countries: Mapped[list[Any] | None] = mapped_column(json_type)
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(json_type)
    error: Mapped[str | None] = mapped_column(String)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class MasterAhrefsMetric(MasterBase):
    __tablename__ = "master_ahrefs_metrics"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_websites.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    domain_rating: Mapped[float] = mapped_column(Float, nullable=False)
    license_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    organic_traffic: Mapped[int | None] = mapped_column(Integer)
    organic_traffic_cost_cents: Mapped[int | None] = mapped_column(Integer)
    organic_keywords: Mapped[int | None] = mapped_column(Integer)
    backlinks_live: Mapped[int | None] = mapped_column(Integer)
    backlinks_all_time: Mapped[int | None] = mapped_column(Integer)
    refdomains_live: Mapped[int | None] = mapped_column(Integer)
    refdomains_all_time: Mapped[int | None] = mapped_column(Integer)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
    __table_args__ = (
        UniqueConstraint(
            "master_website_id",
            "snapshot_date",
            name="uq_master_ahrefs_metrics_website_date",
        ),
    )
