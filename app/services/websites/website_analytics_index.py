from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.master_database import get_master_session
from app.master_models import (
    MasterAhrefsMetric,
    MasterCorpusAnalysis,
    MasterCorpusWord,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsiteCrawl,
    MasterWebsite,
)
from app.models import Website, WebsiteAnalyticsIndex


INDEX_BATCH_SIZE = 2_000


def _country_values(value: object) -> list[Any]:
    if not isinstance(value, list):
        return []
    return value


def _hypestat_values(profile: MasterHypeStatProfile | None) -> dict[str, Any]:
    payload = profile.raw_payload if profile else None
    entry = payload.get("entry") if isinstance(payload, dict) else None
    data = entry.get("data") if isinstance(entry, dict) else payload
    data = data if isinstance(data, dict) else {}
    traffic = data.get("traffic")
    traffic = traffic if isinstance(traffic, dict) else {}
    backlinks = data.get("backlinks")
    backlinks = backlinks if isinstance(backlinks, dict) else {}
    rank = data.get("rank")
    rank = rank if isinstance(rank, dict) else {}
    country_rank = rank.get("country")
    country_rank = country_rank if isinstance(country_rank, dict) else {}
    return {
        "monthly_visits": (
            traffic.get("visits_monthly")
            if profile is None or profile.monthly_visits is None
            else profile.monthly_visits
        ),
        "referring_domains": (
            backlinks.get("referring_domains")
            if profile is None or profile.referring_domains is None
            else profile.referring_domains
        ),
        "global_rank": (
            rank.get("hypestat")
            if profile is None or profile.global_rank is None
            else profile.global_rank
        ),
        "country": (
            country_rank.get("country")
            if profile is None or profile.country is None
            else profile.country
        ),
        "backlink_countries": _country_values(
            backlinks.get("by_country")
            if profile is None or profile.backlink_countries is None
            else profile.backlink_countries
        ),
        "audience_countries": _country_values(
            traffic.get("countries")
            if profile is None or profile.audience_countries is None
            else profile.audience_countries
        ),
    }


def _latest_rows(
    db: Session,
    model: (
        type[MasterPageSpeedScan]
        | type[MasterAhrefsMetric]
        | type[MasterWebsiteCrawl]
    ),
    master_ids: list[UUID],
) -> list[Any]:
    if model is MasterWebsiteCrawl:
        partition = (MasterWebsiteCrawl.master_website_id,)
        order = (
            MasterWebsiteCrawl.crawled_at.desc(),
            MasterWebsiteCrawl.id.desc(),
        )
    elif model is MasterPageSpeedScan:
        partition = (
            MasterPageSpeedScan.master_website_id,
            MasterPageSpeedScan.strategy,
        )
        order = (
            MasterPageSpeedScan.scanned_at.desc(),
            MasterPageSpeedScan.id.desc(),
        )
    else:
        partition = (MasterAhrefsMetric.master_website_id,)
        order = (
            MasterAhrefsMetric.fetched_at.desc(),
            MasterAhrefsMetric.id.desc(),
        )

    ranked = (
        select(
            model.id.label("id"),
            model.master_website_id.label("master_website_id"),
            *(
                (
                    MasterPageSpeedScan.strategy.label("strategy"),
                    MasterPageSpeedScan.performance.label("performance"),
                    MasterPageSpeedScan.accessibility.label("accessibility"),
                    MasterPageSpeedScan.best_practices.label("best_practices"),
                    MasterPageSpeedScan.seo.label("seo"),
                )
                if model is MasterPageSpeedScan
                else (
                    (
                        MasterWebsiteCrawl.crawled_at.label("crawled_at"),
                    )
                    if model is MasterWebsiteCrawl
                    else (
                        MasterAhrefsMetric.domain_rating.label(
                            "domain_rating"
                        ),
                    )
                )
            ),
            func.row_number()
            .over(partition_by=partition, order_by=order)
            .label("row_number"),
        )
        .where(model.master_website_id.in_(master_ids))
        .subquery()
    )
    return list(db.execute(select(ranked).where(ranked.c.row_number == 1)).all())


def get_website_analytics_index_values(
    master_ids: Iterable[UUID],
) -> dict[UUID, dict[str, Any]]:
    ids = list(dict.fromkeys(master_ids))
    if not ids:
        return {}

    db = get_master_session()
    try:
        profiles = {
            profile.master_website_id: profile
            for profile in db.scalars(
                select(MasterHypeStatProfile).where(
                    MasterHypeStatProfile.master_website_id.in_(ids)
                )
            )
        }
        websites = {
            website.id: website
            for website in db.scalars(
                select(MasterWebsite).where(MasterWebsite.id.in_(ids))
            )
        }
        pagespeed_by_key: dict[tuple[UUID, str], Any] = {}
        for row in _latest_rows(db, MasterPageSpeedScan, ids):
            pagespeed_by_key[(row.master_website_id, row.strategy)] = row

        ratings = {
            row.master_website_id: row.domain_rating
            for row in _latest_rows(db, MasterAhrefsMetric, ids)
        }
        latest_crawls = {
            row.master_website_id: row.crawled_at
            for row in _latest_rows(db, MasterWebsiteCrawl, ids)
        }
        corpus_analyses = {
            analysis.master_website_id: analysis
            for analysis in db.scalars(
                select(MasterCorpusAnalysis).where(
                    MasterCorpusAnalysis.master_website_id.in_(ids)
                )
            )
        }
        corpus_words: dict[UUID, list[dict[str, Any]]] = {}
        for word in db.scalars(
            select(MasterCorpusWord)
            .where(MasterCorpusWord.master_website_id.in_(corpus_analyses))
            .order_by(
                MasterCorpusWord.master_website_id,
                MasterCorpusWord.score.desc(),
                MasterCorpusWord.word,
            )
        ):
            corpus_words.setdefault(word.master_website_id, []).append(
                {
                    "word": word.word,
                    "score": word.score,
                    "is_phrase": word.is_phrase,
                }
            )
        result: dict[UUID, dict[str, Any]] = {}
        for master_id in ids:
            profile = profiles.get(master_id)
            hypestat = _hypestat_values(profile)
            website = websites.get(master_id)
            corpus = corpus_analyses.get(master_id)
            desktop = pagespeed_by_key.get((master_id, "desktop"))
            mobile = pagespeed_by_key.get((master_id, "mobile"))
            result[master_id] = {
                **hypestat,
                "ahrefs_domain_rating": (
                    ratings.get(master_id)
                    if master_id in ratings
                    else website.ahrefs_domain_rating if website else None
                ),
                "latest_crawled_at": latest_crawls.get(master_id),
                "corpus_words": corpus_words.get(master_id, []),
                "primary_keyword": (
                    corpus_words.get(master_id, [{}])[0].get("word", "").lower()
                    if corpus_words.get(master_id)
                    else None
                ),
                "corpus_algorithm_version": (
                    corpus.algorithm_version if corpus else None
                ),
                "corpus_source_crawled_at": (
                    corpus.source_crawled_at if corpus else None
                ),
                "corpus_computed_at": corpus.computed_at if corpus else None,
                "pagespeed_desktop_performance": (
                    desktop.performance if desktop else None
                ),
                "pagespeed_desktop_accessibility": (
                    desktop.accessibility if desktop else None
                ),
                "pagespeed_desktop_best_practices": (
                    desktop.best_practices if desktop else None
                ),
                "pagespeed_desktop_seo": desktop.seo if desktop else None,
                "pagespeed_mobile_performance": (
                    mobile.performance if mobile else None
                ),
                "pagespeed_mobile_accessibility": (
                    mobile.accessibility if mobile else None
                ),
                "pagespeed_mobile_best_practices": (
                    mobile.best_practices if mobile else None
                ),
                "pagespeed_mobile_seo": mobile.seo if mobile else None,
            }
        return result
    finally:
        db.close()


def _upsert_index_rows(
    db: Session,
    rows: list[dict[str, Any]],
) -> None:
    if not rows:
        return
    dialect = db.get_bind().dialect.name
    insert = postgres_insert if dialect == "postgresql" else sqlite_insert
    statement = insert(WebsiteAnalyticsIndex).values(rows)
    update_columns = {
        column.name: statement.excluded[column.name]
        for column in WebsiteAnalyticsIndex.__table__.columns
        if column.name not in {"website_id", "organization_id"}
    }
    update_columns["updated_at"] = func.now()
    update_columns["synced_at"] = func.now()
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[WebsiteAnalyticsIndex.website_id],
            set_=update_columns,
        )
    )


def ensure_website_analytics_index(db: Session, website: Website) -> None:
    ensure_website_analytics_indexes(db, [website])


def ensure_website_analytics_indexes(
    db: Session,
    websites: Iterable[Website],
) -> None:
    pending = [
        website
        for website in websites
        if website.master_website_id is not None
        and website.id is not None
    ]
    if not pending:
        return
    existing_ids = set(
        db.scalars(
            select(WebsiteAnalyticsIndex.website_id).where(
                WebsiteAnalyticsIndex.website_id.in_(
                    [website.id for website in pending]
                )
            )
        ).all()
    )
    existing_ids.update(
        item.website_id
        for item in db.new
        if isinstance(item, WebsiteAnalyticsIndex)
    )
    missing = [
        website
        for website in pending
        if website.id not in existing_ids
    ]
    if not missing:
        return
    values_by_id = get_website_analytics_index_values(
        website.master_website_id
        for website in missing
        if website.master_website_id is not None
    )
    db.add_all(
        WebsiteAnalyticsIndex(
            website_id=website.id,
            organization_id=website.organization_id,
            master_website_id=website.master_website_id,
            **values_by_id.get(website.master_website_id, {}),
        )
        for website in missing
        if website.master_website_id is not None
    )


def sync_website_analytics_indexes(
    master_ids: Iterable[UUID],
    *,
    db: Session | None = None,
) -> int:
    ids = list(dict.fromkeys(master_ids))
    if not ids:
        return 0
    values_by_id = get_website_analytics_index_values(ids)
    owns_db = db is None
    db = db or SessionLocal()
    try:
        if not owns_db:
            db.flush()
        websites = db.scalars(
            select(Website).where(Website.master_website_id.in_(ids))
        ).all()
        rows = [
            {
                "website_id": website.id,
                "organization_id": website.organization_id,
                "master_website_id": website.master_website_id,
                **values_by_id.get(website.master_website_id, {}),
            }
            for website in websites
            if website.master_website_id is not None
        ]
        _upsert_index_rows(db, rows)
        if owns_db:
            db.commit()
        return len(rows)
    except Exception:
        db.rollback()
        raise
    finally:
        if owns_db:
            db.close()


def backfill_website_analytics_indexes() -> int:
    db = SessionLocal()
    try:
        pending = db.execute(
            select(Website.id, Website.master_website_id)
            .outerjoin(
                WebsiteAnalyticsIndex,
                WebsiteAnalyticsIndex.website_id == Website.id,
            )
            .where(
                Website.master_website_id.is_not(None),
                or_(
                    WebsiteAnalyticsIndex.website_id.is_(None),
                    WebsiteAnalyticsIndex.synced_at.is_(None),
                ),
            )
            .order_by(Website.id)
        ).all()
    finally:
        db.close()

    synced = 0
    for offset in range(0, len(pending), INDEX_BATCH_SIZE):
        batch = pending[offset : offset + INDEX_BATCH_SIZE]
        synced += sync_website_analytics_indexes(
            master_id for _, master_id in batch if master_id is not None
        )
    return synced
