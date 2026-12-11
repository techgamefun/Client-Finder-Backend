from app.master_models._base import *


class MasterWebsite(MasterBase):
    __tablename__ = "master_websites"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    website_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    category: Mapped[str | None] = mapped_column(String(64))
    page_type: Mapped[str | None] = mapped_column(String(64))
    site_topic: Mapped[list[str]] = mapped_column(
        json_type,
        nullable=False,
        default=list,
    )
    language: Mapped[str | None] = mapped_column(String(35))
    favicon_url: Mapped[str | None] = mapped_column(String(2000))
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


class MasterWebsiteCrawl(MasterBase):
    __tablename__ = "master_website_crawls"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_websites.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    website_url: Mapped[str] = mapped_column(String(2000), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    page_data_object_key: Mapped[str | None] = mapped_column(String(1024))
    page_data_schema_version: Mapped[int | None] = mapped_column(Integer)
    crawled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )
