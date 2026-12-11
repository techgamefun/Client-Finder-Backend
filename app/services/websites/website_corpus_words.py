from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Website, WebsiteCorpusAnalysisJob
from app.schemas.website import (
    WebsiteCorpusAnalysisResponse,
    WebsiteCorpusWordsResponse,
)
from app.services.websites.master_websites import get_master_crawl_corpus_data_by_ids
from app.services.websites.website_corpus_jobs import create_website_corpus_analysis_job

_ANALYSIS_VERSION = 2


def get_website_corpus_words_and_queue(
    db: Session,
    website_ids: list[UUID] | None,
) -> tuple[WebsiteCorpusWordsResponse, list[UUID]]:
    rows, corpus_by_id = _website_crawl_rows(db, website_ids)
    if not rows:
        return WebsiteCorpusWordsResponse(), []

    existing_jobs = db.scalars(
        select(WebsiteCorpusAnalysisJob).where(
            WebsiteCorpusAnalysisJob.website_id.in_(
                [row.id for row, _ in rows],
            ),
        )
    ).all()
    jobs_by_source = {
        (job.website_id, _as_utc(job.source_crawled_at)): job
        for job in existing_jobs
    }

    results = []
    pending_website_ids = []
    failed_website_ids = []
    job_ids = []
    for row, crawl in rows:
        master_data = (
            corpus_by_id.get(row.master_website_id, {})
            if row.master_website_id is not None
            else {}
        )
        corpus = _current_master_corpus(master_data, crawl["crawled_at"])
        if corpus is not None:
            results.append(
                WebsiteCorpusAnalysisResponse(
                    website_id=row.id,
                    domain=row.domain,
                    words=corpus["words"],
                    computed_at=corpus["computed_at"],
                )
            )
            continue
        source_time = _as_utc(crawl["crawled_at"])
        job_key = (row.id, source_time)
        job = jobs_by_source.get(job_key)
        if job is None:
            job = create_website_corpus_analysis_job(
                row.id,
                source_time,
                db,
                check_existing=False,
            )
            if job is not None:
                jobs_by_source[job_key] = job
                job_ids.append(job.id)
            else:
                pending_website_ids.append(row.id)
                continue
        elif job.status == "succeeded":
            job = create_website_corpus_analysis_job(
                row.id,
                source_time,
                db,
                existing_job=job,
            )
            if job is not None:
                jobs_by_source[job_key] = job
                job_ids.append(job.id)
        status = job.status if job is not None else None
        if status in ("queued", "running"):
            pending_website_ids.append(row.id)
        elif status == "failed":
            failed_website_ids.append(row.id)

    if job_ids:
        db.commit()
    return (
        WebsiteCorpusWordsResponse(
            websites=results,
            pending_website_ids=pending_website_ids,
            failed_website_ids=failed_website_ids,
        ),
        job_ids,
    )


def _website_crawl_rows(
    db: Session,
    website_ids: list[UUID] | None,
) -> tuple[
    list[tuple[Website, dict[str, object]]],
    dict[UUID, dict[str, object]],
]:
    if website_ids is not None and not website_ids:
        return [], {}
    statement = (
        select(Website)
        .where(Website.crawl_id.is_not(None))
        .order_by(Website.domain)
    )
    if website_ids is not None:
        statement = statement.where(Website.id.in_(website_ids))
    websites = db.scalars(statement).all()
    crawls, corpora = get_master_crawl_corpus_data_by_ids(
        website.crawl_id
        for website in websites
        if website.crawl_id is not None
    )
    return (
        [
            (website, crawls[website.crawl_id])
            for website in websites
            if website.crawl_id in crawls
        ],
        corpora,
    )


def _current_master_corpus(
    analytics_data: dict[str, object],
    crawled_at: datetime,
) -> dict[str, object] | None:
    corpus = analytics_data.get("corpus")
    if not isinstance(corpus, dict):
        return None
    if corpus.get("algorithm_version") != _ANALYSIS_VERSION:
        return None
    source_crawled_at = _datetime(corpus.get("source_crawled_at"))
    if source_crawled_at is None or not _same_timestamp(
        source_crawled_at,
        crawled_at,
    ):
        return None
    words = corpus.get("words")
    if not isinstance(words, list):
        raise ValueError("Master corpus analytics contains invalid words data.")
    computed_at = _datetime(corpus.get("computed_at"))
    return {
        "words": words,
        "computed_at": _as_utc(computed_at) if computed_at is not None else None,
    }


def _datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return None


def _same_timestamp(
    left: object,
    right: object,
) -> bool:
    left = _datetime(left)
    right = _datetime(right)
    if left is None or right is None:
        return left is right
    return _as_utc(left) == _as_utc(right)


def _as_utc(value: object) -> datetime:
    value = _datetime(value)
    if value is None:
        raise ValueError("A corpus timestamp must be a datetime or ISO string.")
    return (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )
