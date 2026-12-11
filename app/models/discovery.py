from app.models._base import *
from app.models.website import website_search_keywords


class SearchKeyword(TenantOwnedMixin, Base):
    __tablename__ = "search_keywords"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    keyword: Mapped[str] = mapped_column(String(300), nullable=False)
    searched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        index=True,
    )

    websites: Mapped[list["Website"]] = relationship(
        secondary=website_search_keywords,
        back_populates="search_keywords",
        order_by="desc(SearchKeyword.searched_at)",
    )


class DiscoveryProviderJob(TenantOwnedMixin, Base):
    __tablename__ = "discovery_provider_jobs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )
    search_keyword_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("search_keywords.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    external_task_id: Mapped[str] = mapped_column(String(255), nullable=False)
    lot_no: Mapped[str | None] = mapped_column(String(255))
    max_results: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    result_mapping: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    results: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    warning: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
