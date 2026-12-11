from app.master_models._base import *


class MasterCorpusAnalysis(MasterBase):
    __tablename__ = "master_corpus_analyses"

    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_websites.id", ondelete="CASCADE"),
        primary_key=True,
    )
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False)
    source_crawled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )


class MasterCorpusWord(MasterBase):
    __tablename__ = "master_corpus_words"

    master_website_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("master_corpus_analyses.master_website_id", ondelete="CASCADE"),
        primary_key=True,
    )
    word: Mapped[str] = mapped_column(String(255), primary_key=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    is_phrase: Mapped[bool] = mapped_column(nullable=False)
