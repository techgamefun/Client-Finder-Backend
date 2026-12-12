from collections.abc import Iterable
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, and_, case, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased

from app.master_database import get_master_session
from app.master_models import (
    MasterAhrefsMetric,
    MasterCorpusAnalysis,
    MasterCorpusWord,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsite,
    MasterWebsiteCrawl,
)
from app.models import Website


ANALYTICS_QUERY_BATCH_SIZE = 10_000
PAGE_SPEED_CATEGORIES = (
    "performance",
    "accessibility",
    "best-practices",
    "seo",
)


@dataclass
class MasterWebsiteAnalyticsAggregate:
    rating_values: list[float] = field(default_factory=list)
    hypestat_count: int = 0
    pagespeed_any_count: int = 0
    pagespeed_counts: dict[str, int] = field(
        default_factory=lambda: {"desktop": 0, "mobile": 0}
    )
    pagespeed_sums: dict[str, dict[str, float]] = field(
        default_factory=lambda: {
            strategy: {category: 0.0 for category in PAGE_SPEED_CATEGORIES}
            for strategy in ("desktop", "mobile")
        }
    )
    pagespeed_value_counts: dict[str, dict[str, int]] = field(
        default_factory=lambda: {
            strategy: {category: 0 for category in PAGE_SPEED_CATEGORIES}
            for strategy in ("desktop", "mobile")
        }
    )
    pagespeed_performance_bands: dict[str, dict[str, int]] = field(
        default_factory=lambda: {
            strategy: {
                "poor": 0,
                "needs_improvement": 0,
                "good": 0,
            }
            for strategy in ("desktop", "mobile")
        }
    )
    analyzed_websites: int = 0
    word_counts: dict[str, int] = field(default_factory=dict)
    phrase_counts: dict[str, int] = field(default_factory=dict)


def get_master_website_analytics_aggregate(
    website_links: Iterable[tuple[UUID, UUID | None, UUID | None]],
) -> MasterWebsiteAnalyticsAggregate:
    aggregate = MasterWebsiteAnalyticsAggregate()
    db = get_master_session()
    try:
        for link_batch in _link_batches(website_links):
            master_ids = list(
                dict.fromkeys(
                    master_website_id
                    for _, master_website_id, _ in link_batch
                    if master_website_id is not None
                )
            )
            crawl_ids = list(
                dict.fromkeys(
                    crawl_id
                    for _, _, crawl_id in link_batch
                    if crawl_id is not None
                )
            )
            if not master_ids:
                continue

            crawl_dates = {
                crawl_id: crawled_at
                for crawl_id, crawled_at in db.execute(
                    select(
                        MasterWebsiteCrawl.id,
                        MasterWebsiteCrawl.crawled_at,
                    ).where(MasterWebsiteCrawl.id.in_(crawl_ids))
                )
            }
            ratings_by_master = _ratings_by_master(db, master_ids)
            pagespeed_by_master = _latest_pagespeed_by_master(db, master_ids)
            hypestat_by_master = _hypestat_by_master(db, master_ids)
            valid_corpus_links = _valid_corpus_ids(
                db,
                master_ids,
                _crawl_ids_by_master(link_batch),
                crawl_dates,
            )

            corpus_counts_by_master = _corpus_counts_by_master(
                db,
                {
                    master_website_id
                    for master_website_id, _ in valid_corpus_links
                },
            )
            for _, master_website_id, crawl_id in link_batch:
                if master_website_id is None:
                    continue
                rating = ratings_by_master.get(master_website_id)
                if isinstance(rating, (int, float)) and not isinstance(rating, bool):
                    aggregate.rating_values.append(float(rating))

                if hypestat_by_master.get(master_website_id) is True:
                    aggregate.hypestat_count += 1

                pagespeed = pagespeed_by_master.get(master_website_id, {})
                has_pagespeed = False
                for strategy in ("desktop", "mobile"):
                    scores = pagespeed.get(strategy)
                    if not isinstance(scores, dict):
                        continue
                    has_pagespeed = True
                    aggregate.pagespeed_counts[strategy] += 1
                    performance = scores.get("performance")
                    if isinstance(performance, int) and not isinstance(
                        performance,
                        bool,
                    ):
                        if performance < 50:
                            aggregate.pagespeed_performance_bands[strategy][
                                "poor"
                            ] += 1
                        elif performance < 90:
                            aggregate.pagespeed_performance_bands[
                                strategy
                            ][
                                "needs_improvement"
                            ] += 1
                        else:
                            aggregate.pagespeed_performance_bands[strategy][
                                "good"
                            ] += 1
                    for category in PAGE_SPEED_CATEGORIES:
                        value = scores.get(category)
                        if isinstance(value, int) and not isinstance(value, bool):
                            aggregate.pagespeed_sums[strategy][category] += value
                            aggregate.pagespeed_value_counts[strategy][
                                category
                            ] += 1
                if has_pagespeed:
                    aggregate.pagespeed_any_count += 1

                corpus_counts = corpus_counts_by_master.get(
                    master_website_id,
                    (set(), set()),
                )
                if (
                    crawl_id is not None
                    and (master_website_id, crawl_id) in valid_corpus_links
                ):
                    aggregate.analyzed_websites += 1
                    for keyword in corpus_counts[0]:
                        aggregate.word_counts[keyword] = (
                            aggregate.word_counts.get(keyword, 0) + 1
                        )
                    for keyword in corpus_counts[1]:
                        aggregate.phrase_counts[keyword] = (
                            aggregate.phrase_counts.get(keyword, 0) + 1
                        )

        return aggregate
    finally:
        db.close()


def _link_batches(
    website_links: Iterable[tuple[UUID, UUID | None, UUID | None]],
) -> Iterable[list[tuple[UUID, UUID | None, UUID | None]]]:
    batch: list[tuple[UUID, UUID | None, UUID | None]] = []
    for link in website_links:
        batch.append(link)
        if len(batch) == ANALYTICS_QUERY_BATCH_SIZE:
            yield batch
            batch = []
    if batch:
        yield batch


def _crawl_ids_by_master(
    links: list[tuple[UUID, UUID | None, UUID | None]],
) -> dict[UUID, set[UUID]]:
    result: dict[UUID, set[UUID]] = defaultdict(set)
    for _, master_website_id, crawl_id in links:
        if master_website_id is not None and crawl_id is not None:
            result[master_website_id].add(crawl_id)
    return result


def _ratings_by_master(
    db: Session,
    master_ids: list[UUID],
) -> dict[UUID, float | None]:
    latest_metrics = (
        select(
            MasterAhrefsMetric.master_website_id.label("master_website_id"),
            MasterAhrefsMetric.domain_rating.label("domain_rating"),
            func.row_number()
            .over(
                partition_by=MasterAhrefsMetric.master_website_id,
                order_by=(
                    MasterAhrefsMetric.fetched_at.desc(),
                    MasterAhrefsMetric.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(MasterAhrefsMetric.master_website_id.in_(master_ids))
        .subquery()
    )
    latest_rating = aliased(latest_metrics)
    return {
        master_website_id: rating
        for master_website_id, rating in db.execute(
            select(
                MasterWebsite.id,
                case(
                    (
                        latest_rating.c.domain_rating.is_not(None),
                        latest_rating.c.domain_rating,
                    ),
                    else_=MasterWebsite.ahrefs_domain_rating,
                ),
            )
            .outerjoin(
                latest_rating,
                and_(
                    latest_rating.c.master_website_id == MasterWebsite.id,
                    latest_rating.c.row_number == 1,
                ),
            )
            .where(MasterWebsite.id.in_(master_ids))
        )
    }


def _latest_pagespeed_by_master(
    db: Session,
    master_ids: list[UUID],
) -> dict[UUID, dict[str, dict[str, int | None]]]:
    ranked_scans = (
        select(
            MasterPageSpeedScan.master_website_id.label("master_website_id"),
            MasterPageSpeedScan.strategy.label("strategy"),
            MasterPageSpeedScan.performance.label("performance"),
            MasterPageSpeedScan.accessibility.label("accessibility"),
            MasterPageSpeedScan.best_practices.label("best_practices"),
            MasterPageSpeedScan.seo.label("seo"),
            func.row_number()
            .over(
                partition_by=(
                    MasterPageSpeedScan.master_website_id,
                    MasterPageSpeedScan.strategy,
                ),
                order_by=(
                    MasterPageSpeedScan.scanned_at.desc(),
                    MasterPageSpeedScan.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(
            MasterPageSpeedScan.master_website_id.in_(master_ids),
            MasterPageSpeedScan.strategy.in_(("desktop", "mobile")),
        )
        .subquery()
    )
    result: dict[UUID, dict[str, dict[str, int | None]]] = {}
    for (
        master_website_id,
        strategy,
        performance,
        accessibility,
        best_practices,
        seo,
    ) in db.execute(
        select(
            ranked_scans.c.master_website_id,
            ranked_scans.c.strategy,
            ranked_scans.c.performance,
            ranked_scans.c.accessibility,
            ranked_scans.c.best_practices,
            ranked_scans.c.seo,
        ).where(ranked_scans.c.row_number == 1)
    ):
        result.setdefault(master_website_id, {})[strategy] = {
            "performance": performance,
            "accessibility": accessibility,
            "best-practices": best_practices,
            "seo": seo,
        }
    return result


def _hypestat_by_master(db: Session, master_ids: list[UUID]) -> dict[UUID, bool]:
    payload_type = (
        func.jsonb_typeof(MasterHypeStatProfile.raw_payload)
        if db.get_bind().dialect.name == "postgresql"
        else func.json_type(MasterHypeStatProfile.raw_payload)
    )
    return {
        master_website_id: True
        for master_website_id, in db.execute(
            select(MasterHypeStatProfile.master_website_id).where(
                MasterHypeStatProfile.master_website_id.in_(master_ids),
                MasterHypeStatProfile.status == "succeeded",
                payload_type == "object",
            )
        )
    }


def _valid_corpus_ids(
    db: Session,
    master_ids: list[UUID],
    crawl_ids_by_master: dict[UUID, set[UUID]],
    crawl_dates: dict[UUID, datetime],
) -> set[tuple[UUID, UUID]]:
    valid_links: set[tuple[UUID, UUID]] = set()
    for master_website_id, algorithm_version, source_crawled_at in db.execute(
        select(
            MasterCorpusAnalysis.master_website_id,
            MasterCorpusAnalysis.algorithm_version,
            MasterCorpusAnalysis.source_crawled_at,
        ).where(MasterCorpusAnalysis.master_website_id.in_(master_ids))
    ):
        if algorithm_version != 2 or source_crawled_at is None:
            continue
        for crawl_id in crawl_ids_by_master.get(master_website_id, set()):
            crawled_at = crawl_dates.get(crawl_id)
            if (
                crawled_at is not None
                and _utc_datetime(source_crawled_at)
                == _utc_datetime(crawled_at)
            ):
                valid_links.add((master_website_id, crawl_id))
    return valid_links


def _corpus_counts_by_master(
    db: Session,
    master_ids: set[UUID],
) -> dict[UUID, tuple[set[str], set[str]]]:
    result: dict[UUID, tuple[set[str], set[str]]] = {}
    if not master_ids:
        return result
    for master_website_id, word, is_phrase in db.execute(
        select(
            MasterCorpusWord.master_website_id,
            MasterCorpusWord.word,
            MasterCorpusWord.is_phrase,
        )
        .where(MasterCorpusWord.master_website_id.in_(master_ids))
        .order_by(
            MasterCorpusWord.master_website_id,
            MasterCorpusWord.word,
        )
    ):
        normalized = " ".join(word.casefold().split())
        if not normalized:
            continue
        words, phrases = result.setdefault(
            master_website_id,
            (set(), set()),
        )
        target = phrases if is_phrase else words
        target.add(normalized)
    return result


def get_master_analytics_by_ids(
    master_website_ids: Iterable[UUID],
) -> dict[UUID, dict[str, object]]:
    ids = set(master_website_ids)
    if not ids:
        return {}
    db = get_master_session()
    try:
        websites = db.scalars(
            select(MasterWebsite).where(MasterWebsite.id.in_(ids))
        ).all()
        result: dict[UUID, dict[str, object]] = {}
        for website in websites:
            site_data: dict[str, object] = {
                "category": website.category,
                "page_type": website.page_type,
                "content_rating": website.content_rating,
                "content_tags": website.content_tags or [],
                "content_classification_manual": (
                    website.content_classification_manual
                ),
                "site_topic": website.site_topic or [],
                "language": website.language,
                "favicon_url": website.favicon_url,
                "ahrefs_domain_rating": website.ahrefs_domain_rating,
                "ahrefs_domain_rating_license_url": (
                    website.ahrefs_domain_rating_license_url
                ),
                "ahrefs_domain_rating_fetched_at": (
                    _iso(website.ahrefs_domain_rating_fetched_at)
                ),
            }
            site_data["site"] = deepcopy(site_data)
            result[website.id] = site_data

        website_ids = list(result)
        if not website_ids:
            return result

        crawls_by_website: dict[UUID, list[MasterWebsiteCrawl]] = defaultdict(list)
        for crawl in db.scalars(
            select(MasterWebsiteCrawl)
            .where(MasterWebsiteCrawl.master_website_id.in_(website_ids))
            .order_by(
                MasterWebsiteCrawl.crawled_at,
                MasterWebsiteCrawl.id,
            )
        ):
            crawls_by_website[crawl.master_website_id].append(crawl)
        for website_id, crawls in crawls_by_website.items():
            data = result[website_id]
            data["crawls"] = {
                str(crawl.id): _crawl_data(crawl)
                for crawl in crawls
            }
            data["latest_crawl"] = _crawl_data(crawls[-1])

        for profile in db.scalars(
            select(MasterHypeStatProfile).where(
                MasterHypeStatProfile.master_website_id.in_(website_ids),
            )
        ):
            result[profile.master_website_id]["hypestat"] = {
                "status": profile.status,
                "payload": deepcopy(profile.raw_payload),
                "error": profile.error,
                "checked_at": _iso(profile.checked_at),
                "fetched_at": _iso(profile.fetched_at),
            }

        scans_by_website: dict[UUID, list[MasterPageSpeedScan]] = defaultdict(list)
        for scan in db.scalars(
            select(MasterPageSpeedScan)
            .where(MasterPageSpeedScan.master_website_id.in_(website_ids))
            .order_by(MasterPageSpeedScan.scanned_at, MasterPageSpeedScan.id)
        ):
            scans_by_website[scan.master_website_id].append(scan)
        for website_id, scans in scans_by_website.items():
            data = result[website_id]
            data["pagespeed_scans"] = {
                str(scan.id): _pagespeed_data(scan)
                for scan in scans
            }
            for strategy in ("desktop", "mobile"):
                latest = next(
                    (scan for scan in reversed(scans) if scan.strategy == strategy),
                    None,
                )
                if latest is not None:
                    data[f"pagespeed_{strategy}"] = _pagespeed_data(
                        latest,
                        include_strategy=True,
                    )

        metrics_by_website: dict[UUID, list[MasterAhrefsMetric]] = defaultdict(list)
        for metric in db.scalars(
            select(MasterAhrefsMetric)
            .where(MasterAhrefsMetric.master_website_id.in_(website_ids))
            .order_by(MasterAhrefsMetric.fetched_at, MasterAhrefsMetric.id)
        ):
            metrics_by_website[metric.master_website_id].append(metric)
        for website_id, ahrefs_metrics in metrics_by_website.items():
            data = result[website_id]
            data["ahrefs_metrics"] = {
                str(metric.id): _ahrefs_data(metric)
                for metric in ahrefs_metrics
            }
            latest_metric = ahrefs_metrics[-1]
            data["ahrefs"] = {
                "domain_rating": latest_metric.domain_rating,
                "license_url": latest_metric.license_url,
                "fetched_at": _iso(latest_metric.fetched_at),
            }

        corpora = {
            corpus.master_website_id: corpus
            for corpus in db.scalars(
                select(MasterCorpusAnalysis).where(
                    MasterCorpusAnalysis.master_website_id.in_(website_ids),
                )
            )
        }
        words_by_website: dict[UUID, list[MasterCorpusWord]] = defaultdict(list)
        for word in db.scalars(
            select(MasterCorpusWord)
            .where(MasterCorpusWord.master_website_id.in_(website_ids))
            .order_by(
                MasterCorpusWord.master_website_id,
                MasterCorpusWord.word,
            )
        ):
            words_by_website[word.master_website_id].append(word)
        for website_id, corpus in corpora.items():
            result[website_id]["corpus"] = {
                "words": [
                    {
                        "word": word.word,
                        "score": word.score,
                        "is_phrase": word.is_phrase,
                    }
                    for word in words_by_website[website_id]
                ],
                "algorithm_version": corpus.algorithm_version,
                "source_crawled_at": _iso(corpus.source_crawled_at),
                "computed_at": _iso(corpus.computed_at),
            }
        return result
    finally:
        db.close()


def get_master_website_analytics_summary(
    website_links: Iterable[tuple[UUID | None, UUID | None]],
) -> tuple[
    dict[UUID, dict[str, object]],
    dict[UUID, dict[str, object]],
]:
    links = {
        (master_website_id, crawl_id)
        for master_website_id, crawl_id in website_links
        if master_website_id is not None
    }
    master_website_ids = sorted(
        {master_website_id for master_website_id, _ in links},
        key=str,
    )
    crawl_ids = sorted(
        {crawl_id for _, crawl_id in links if crawl_id is not None},
        key=str,
    )
    if not master_website_ids and not crawl_ids:
        return {}, {}

    db = get_master_session()
    try:
        analytics: dict[UUID, dict[str, object]] = {}
        crawls: dict[UUID, dict[str, object]] = {}

        for crawl_batch in _batches(crawl_ids):
            for crawl_id, crawled_at in db.execute(
                select(
                    MasterWebsiteCrawl.id,
                    MasterWebsiteCrawl.crawled_at,
                ).where(MasterWebsiteCrawl.id.in_(crawl_batch))
            ):
                crawls[crawl_id] = {"crawled_at": _iso(crawled_at)}

        crawl_dates_by_website: dict[UUID, set[datetime]] = defaultdict(set)
        for master_website_id, crawl_id in links:
            if crawl_id is None:
                continue
            crawled_at = crawls.get(crawl_id, {}).get("crawled_at")
            if isinstance(crawled_at, str):
                parsed_crawled_at = _datetime(crawled_at)
                if parsed_crawled_at is not None:
                    crawl_dates_by_website[master_website_id].add(
                        _utc_datetime(parsed_crawled_at),
                    )

        for website_batch in _batches(master_website_ids):
            for master_website_id, rating in db.execute(
                select(
                    MasterWebsite.id,
                    MasterWebsite.ahrefs_domain_rating,
                ).where(MasterWebsite.id.in_(website_batch))
            ):
                analytics[master_website_id] = {
                    "site": {"ahrefs_domain_rating": rating},
                }

            ranked_scans = (
                select(
                    MasterPageSpeedScan.master_website_id.label(
                        "master_website_id",
                    ),
                    MasterPageSpeedScan.strategy.label("strategy"),
                    MasterPageSpeedScan.performance.label("performance"),
                    MasterPageSpeedScan.accessibility.label("accessibility"),
                    MasterPageSpeedScan.best_practices.label("best_practices"),
                    MasterPageSpeedScan.seo.label("seo"),
                    func.row_number()
                    .over(
                        partition_by=(
                            MasterPageSpeedScan.master_website_id,
                            MasterPageSpeedScan.strategy,
                        ),
                        order_by=(
                            MasterPageSpeedScan.scanned_at.desc(),
                            MasterPageSpeedScan.id.desc(),
                        ),
                    )
                    .label("row_number"),
                )
                .where(
                    MasterPageSpeedScan.master_website_id.in_(website_batch),
                    MasterPageSpeedScan.strategy.in_(("desktop", "mobile")),
                )
                .subquery()
            )
            for (
                master_website_id,
                strategy,
                performance,
                accessibility,
                best_practices,
                seo,
            ) in db.execute(
                select(
                    ranked_scans.c.master_website_id,
                    ranked_scans.c.strategy,
                    ranked_scans.c.performance,
                    ranked_scans.c.accessibility,
                    ranked_scans.c.best_practices,
                    ranked_scans.c.seo,
                ).where(ranked_scans.c.row_number == 1)
            ):
                analytics.setdefault(master_website_id, {})[
                    f"pagespeed_{strategy}"
                ] = {
                    "category_scores": {
                        "performance": performance,
                        "accessibility": accessibility,
                        "best-practices": best_practices,
                        "seo": seo,
                    },
                }

            profile_payload_type = (
                func.jsonb_typeof(MasterHypeStatProfile.raw_payload)
                if db.get_bind().dialect.name == "postgresql"
                else func.json_type(MasterHypeStatProfile.raw_payload)
            )
            for master_website_id, profile_status, payload_type in db.execute(
                select(
                    MasterHypeStatProfile.master_website_id,
                    MasterHypeStatProfile.status,
                    profile_payload_type,
                ).where(
                    MasterHypeStatProfile.master_website_id.in_(website_batch),
                )
            ):
                analytics.setdefault(master_website_id, {})["hypestat"] = {
                    "status": profile_status,
                    "payload": {} if payload_type == "object" else None,
                }

            ranked_metrics = (
                select(
                    MasterAhrefsMetric.master_website_id.label(
                        "master_website_id",
                    ),
                    MasterAhrefsMetric.domain_rating.label("domain_rating"),
                    func.row_number()
                    .over(
                        partition_by=MasterAhrefsMetric.master_website_id,
                        order_by=(
                            MasterAhrefsMetric.fetched_at.desc(),
                            MasterAhrefsMetric.id.desc(),
                        ),
                    )
                    .label("row_number"),
                )
                .where(
                    MasterAhrefsMetric.master_website_id.in_(website_batch),
                )
                .subquery()
            )
            for master_website_id, domain_rating in db.execute(
                select(
                    ranked_metrics.c.master_website_id,
                    ranked_metrics.c.domain_rating,
                ).where(ranked_metrics.c.row_number == 1)
            ):
                analytics.setdefault(master_website_id, {})["ahrefs"] = {
                    "domain_rating": domain_rating,
                }

            for (
                master_website_id,
                algorithm_version,
                source_crawled_at,
                computed_at,
            ) in db.execute(
                select(
                    MasterCorpusAnalysis.master_website_id,
                    MasterCorpusAnalysis.algorithm_version,
                    MasterCorpusAnalysis.source_crawled_at,
                    MasterCorpusAnalysis.computed_at,
                ).where(
                    MasterCorpusAnalysis.master_website_id.in_(website_batch),
                )
            ):
                if (
                    algorithm_version != 2
                    or source_crawled_at is None
                    or _utc_datetime(source_crawled_at)
                    not in crawl_dates_by_website.get(master_website_id, set())
                ):
                    continue
                analytics.setdefault(master_website_id, {})["corpus"] = {
                    "words": [],
                    "algorithm_version": algorithm_version,
                    "source_crawled_at": _iso(source_crawled_at),
                    "computed_at": _iso(computed_at),
                }

            corpus_ids = [
                master_website_id
                for master_website_id in website_batch
                if "corpus" in analytics.get(master_website_id, {})
            ]
            if corpus_ids:
                for master_website_id, word, score, is_phrase in db.execute(
                    select(
                        MasterCorpusWord.master_website_id,
                        MasterCorpusWord.word,
                        MasterCorpusWord.score,
                        MasterCorpusWord.is_phrase,
                    )
                    .where(MasterCorpusWord.master_website_id.in_(corpus_ids))
                    .order_by(
                        MasterCorpusWord.master_website_id,
                        MasterCorpusWord.word,
                    )
                ).yield_per(1_000):
                    corpus = analytics[master_website_id]["corpus"]
                    if isinstance(corpus, dict):
                        words = corpus["words"]
                        if isinstance(words, list):
                            words.append(
                                {
                                    "word": word,
                                    "score": score,
                                    "is_phrase": is_phrase,
                                },
                            )

        return analytics, crawls
    finally:
        db.close()


def _batches(values: list[UUID]) -> Iterable[list[UUID]]:
    for offset in range(0, len(values), ANALYTICS_QUERY_BATCH_SIZE):
        yield values[offset : offset + ANALYTICS_QUERY_BATCH_SIZE]


def get_master_corpus_data_by_ids(
    master_website_ids: Iterable[UUID],
) -> dict[UUID, dict[str, object]]:
    ids = set(master_website_ids)
    if not ids:
        return {}
    db = get_master_session()
    try:
        analyses = {
            analysis.master_website_id: analysis
            for analysis in db.scalars(
                select(MasterCorpusAnalysis).where(
                    MasterCorpusAnalysis.master_website_id.in_(ids),
                )
            )
        }
        words_by_website: dict[UUID, list[dict[str, object]]] = defaultdict(list)
        for word in db.scalars(
            select(MasterCorpusWord)
            .where(MasterCorpusWord.master_website_id.in_(analyses))
            .order_by(
                MasterCorpusWord.master_website_id,
                MasterCorpusWord.word,
            )
        ):
            words_by_website[word.master_website_id].append(
                {
                    "word": word.word,
                    "score": word.score,
                    "is_phrase": word.is_phrase,
                }
            )
        return {
            website_id: {
                "corpus": {
                    "words": words_by_website[website_id],
                    "algorithm_version": analysis.algorithm_version,
                    "source_crawled_at": _iso(analysis.source_crawled_at),
                    "computed_at": _iso(analysis.computed_at),
                }
            }
            for website_id, analysis in analyses.items()
        }
    finally:
        db.close()


def get_master_crawl_corpus_data_by_ids(
    crawl_ids: Iterable[UUID],
) -> tuple[
    dict[UUID, dict[str, object]],
    dict[UUID, dict[str, object]],
]:
    ids = set(crawl_ids)
    if not ids:
        return {}, {}
    db = get_master_session()
    try:
        rows = db.execute(
            select(
                MasterWebsiteCrawl,
                MasterWebsite.category,
                MasterCorpusAnalysis.algorithm_version,
                MasterCorpusAnalysis.source_crawled_at,
                MasterCorpusAnalysis.computed_at,
                MasterCorpusWord.word,
                MasterCorpusWord.score,
                MasterCorpusWord.is_phrase,
            )
            .join(
                MasterWebsite,
                MasterWebsite.id == MasterWebsiteCrawl.master_website_id,
            )
            .outerjoin(
                MasterCorpusAnalysis,
                MasterCorpusAnalysis.master_website_id == MasterWebsite.id,
            )
            .outerjoin(
                MasterCorpusWord,
                MasterCorpusWord.master_website_id
                == MasterCorpusAnalysis.master_website_id,
            )
            .where(MasterWebsiteCrawl.id.in_(ids))
            .order_by(
                MasterWebsiteCrawl.id,
                MasterCorpusWord.word,
            )
        )
        crawls: dict[UUID, dict[str, object]] = {}
        corpora: dict[UUID, dict[str, object]] = {}
        for (
            crawl,
            category,
            algorithm_version,
            source_crawled_at,
            computed_at,
            word,
            score,
            is_phrase,
        ) in rows:
            crawls[crawl.id] = {
                **_crawl_data(crawl),
                "site_type": category,
            }
            if algorithm_version is None:
                continue
            corpus = corpora.setdefault(
                crawl.master_website_id,
                {
                    "corpus": {
                        "words": [],
                        "algorithm_version": algorithm_version,
                        "source_crawled_at": _iso(source_crawled_at),
                        "computed_at": _iso(computed_at),
                    }
                },
            )["corpus"]
            if word is not None:
                corpus["words"].append(
                    {
                        "word": word,
                        "score": score,
                        "is_phrase": is_phrase,
                    }
                )
        return crawls, corpora
    finally:
        db.close()


def get_master_registry_analytics_by_ids(
    master_website_ids: Iterable[UUID],
) -> dict[UUID, dict[str, object]]:
    ids = set(master_website_ids)
    if not ids:
        return {}

    ranked_crawls = (
        select(
            MasterWebsiteCrawl,
            func.row_number()
            .over(
                partition_by=MasterWebsiteCrawl.master_website_id,
                order_by=(
                    MasterWebsiteCrawl.crawled_at.desc(),
                    MasterWebsiteCrawl.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(MasterWebsiteCrawl.master_website_id.in_(ids))
        .subquery()
    )
    latest_crawl = aliased(MasterWebsiteCrawl, ranked_crawls)

    ranked_pagespeed_scans = (
        select(
            MasterPageSpeedScan,
            func.row_number()
            .over(
                partition_by=(
                    MasterPageSpeedScan.master_website_id,
                    MasterPageSpeedScan.strategy,
                ),
                order_by=(
                    MasterPageSpeedScan.scanned_at.desc(),
                    MasterPageSpeedScan.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(MasterPageSpeedScan.master_website_id.in_(ids))
        .subquery()
    )
    latest_pagespeed_scan = aliased(
        MasterPageSpeedScan,
        ranked_pagespeed_scans,
    )

    ranked_ahrefs_metrics = (
        select(
            MasterAhrefsMetric,
            func.row_number()
            .over(
                partition_by=MasterAhrefsMetric.master_website_id,
                order_by=(
                    MasterAhrefsMetric.fetched_at.desc(),
                    MasterAhrefsMetric.id.desc(),
                ),
            )
            .label("row_number"),
        )
        .where(MasterAhrefsMetric.master_website_id.in_(ids))
        .subquery()
    )
    latest_ahrefs_metric = aliased(
        MasterAhrefsMetric,
        ranked_ahrefs_metrics,
    )
    ranked_corpus_words = (
        select(
            MasterCorpusWord.master_website_id.label("master_website_id"),
            MasterCorpusWord.word.label("word"),
            func.row_number()
            .over(
                partition_by=MasterCorpusWord.master_website_id,
                order_by=(
                    MasterCorpusWord.score.desc(),
                    MasterCorpusWord.word,
                ),
            )
            .label("row_number"),
        )
        .where(MasterCorpusWord.master_website_id.in_(ids))
        .subquery()
    )

    db = get_master_session()
    try:
        statement = (
            select(
                MasterWebsite,
                MasterHypeStatProfile,
                latest_crawl,
                latest_pagespeed_scan,
                latest_ahrefs_metric,
                MasterCorpusAnalysis,
                ranked_corpus_words.c.word,
            )
            .outerjoin(
                MasterHypeStatProfile,
                MasterHypeStatProfile.master_website_id == MasterWebsite.id,
            )
            .outerjoin(
                latest_crawl,
                and_(
                    latest_crawl.master_website_id == MasterWebsite.id,
                    ranked_crawls.c.row_number == 1,
                ),
            )
            .outerjoin(
                latest_pagespeed_scan,
                and_(
                    latest_pagespeed_scan.master_website_id == MasterWebsite.id,
                    ranked_pagespeed_scans.c.row_number == 1,
                ),
            )
            .outerjoin(
                latest_ahrefs_metric,
                and_(
                    latest_ahrefs_metric.master_website_id == MasterWebsite.id,
                    ranked_ahrefs_metrics.c.row_number == 1,
                ),
            )
            .outerjoin(
                MasterCorpusAnalysis,
                and_(
                    MasterCorpusAnalysis.master_website_id
                    == MasterWebsite.id,
                    MasterCorpusAnalysis.algorithm_version == 2,
                    MasterCorpusAnalysis.source_crawled_at
                    == latest_crawl.crawled_at,
                ),
            )
            .outerjoin(
                ranked_corpus_words,
                and_(
                    ranked_corpus_words.c.master_website_id
                    == MasterCorpusAnalysis.master_website_id,
                    ranked_corpus_words.c.row_number <= 5,
                ),
            )
            .where(MasterWebsite.id.in_(ids))
            .order_by(
                MasterWebsite.id,
                ranked_corpus_words.c.row_number,
            )
        )
        result: dict[UUID, dict[str, object]] = {}
        for (
            website,
            hypestat_profile,
            crawl,
            scan,
            ahrefs_metric,
            corpus_analysis,
            corpus_word,
        ) in db.execute(statement):
            data = result.get(website.id)
            if data is None:
                site_data: dict[str, object] = {
                    "category": website.category,
                    "page_type": website.page_type,
                    "content_rating": website.content_rating,
                    "content_tags": website.content_tags or [],
                    "content_classification_manual": (
                        website.content_classification_manual
                    ),
                    "site_topic": website.site_topic or [],
                    "language": website.language,
                    "favicon_url": website.favicon_url,
                    "ahrefs_domain_rating": website.ahrefs_domain_rating,
                    "ahrefs_domain_rating_license_url": (
                        website.ahrefs_domain_rating_license_url
                    ),
                    "ahrefs_domain_rating_fetched_at": (
                        _iso(website.ahrefs_domain_rating_fetched_at)
                    ),
                }
                data = {
                    **site_data,
                    "site": deepcopy(site_data),
                }
                result[website.id] = data

            if hypestat_profile is not None:
                data["hypestat"] = {
                    "payload": deepcopy(hypestat_profile.raw_payload),
                }
                data["hypestat_summary"] = {
                    "monthly_visits": hypestat_profile.monthly_visits,
                    "referring_domains": hypestat_profile.referring_domains,
                    "global_rank": hypestat_profile.global_rank,
                    "country": hypestat_profile.country,
                    "backlink_countries": (
                        deepcopy(hypestat_profile.backlink_countries) or []
                    ),
                    "audience_countries": (
                        deepcopy(hypestat_profile.audience_countries) or []
                    ),
                }
            if crawl is not None:
                data["latest_crawl"] = _crawl_data(crawl)
            if scan is not None:
                data[f"pagespeed_{scan.strategy}"] = _pagespeed_data(
                    scan,
                    include_strategy=True,
                )
            if ahrefs_metric is not None:
                data["ahrefs"] = {
                    "domain_rating": ahrefs_metric.domain_rating,
                    "license_url": ahrefs_metric.license_url,
                    "fetched_at": _iso(ahrefs_metric.fetched_at),
                }
            if corpus_analysis is not None:
                data.setdefault("keywords", [])
                keywords = data["keywords"]
                if (
                    isinstance(keywords, list)
                    and corpus_word is not None
                    and corpus_word not in keywords
                ):
                    keywords.append(corpus_word)
        return result
    finally:
        db.close()


def get_master_crawls_by_ids(
    crawl_ids: Iterable[UUID],
) -> dict[UUID, dict[str, object]]:
    ids = set(crawl_ids)
    if not ids:
        return {}
    db = get_master_session()
    try:
        crawls = db.scalars(
            select(MasterWebsiteCrawl).where(MasterWebsiteCrawl.id.in_(ids))
        ).all()
        websites = {
            website.id: website
            for website in db.scalars(
                select(MasterWebsite).where(
                    MasterWebsite.id.in_(
                        {crawl.master_website_id for crawl in crawls},
                    ),
                )
            ).all()
        }
        return {
            crawl.id: {
                **_crawl_data(crawl),
                "site_type": websites[crawl.master_website_id].category,
            }
            for crawl in crawls
            if crawl.master_website_id in websites
        }
    finally:
        db.close()


def ensure_master_website_link(db: Session, website: Website) -> UUID:
    if website.master_website_id is None:
        website.master_website_id = get_or_create_master_website(
            website.domain,
            website.website_url,
        )
        db.flush()
    from app.services.websites.website_analytics_index import (
        ensure_website_analytics_indexes,
    )

    ensure_website_analytics_indexes(db, [website])
    return website.master_website_id


def _remove_none_values(values: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in values.items() if value is not None}


def get_or_create_master_website(
    domain: str,
    canonical_url: str,
    analytics_data: dict[str, object] | None = None,
) -> UUID:
    db = get_master_session()
    try:
        values = {
            "domain": domain,
            "website_url": canonical_url,
        }
        dialect_name = db.get_bind().dialect.name
        if dialect_name == "postgresql":
            statement = insert(MasterWebsite).values(**values)
        elif dialect_name == "sqlite":
            statement = sqlite_insert(MasterWebsite).values(**values)
        else:
            statement = None
        if statement is not None:
            db.execute(
                statement.on_conflict_do_nothing(
                    index_elements=[MasterWebsite.domain],
                )
            )
        else:
            existing = db.scalar(
                select(MasterWebsite).where(MasterWebsite.domain == domain)
            )
            if existing is None:
                db.add(MasterWebsite(**values))
                db.flush()
        website = db.scalar(
            select(MasterWebsite).where(MasterWebsite.domain == domain)
        )
        if website is None:
            raise RuntimeError(f"Could not create or load master website {domain!r}.")
        website.website_url = canonical_url
        if analytics_data:
            _apply_analytics(db, website, analytics_data)
        db.commit()
        return website.id
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_or_create_master_websites(
    websites: list[tuple[str, str]],
) -> dict[str, UUID]:
    websites_by_domain = dict(websites)
    if not websites_by_domain:
        return {}

    db = get_master_session()
    try:
        values = [
            {"domain": domain, "website_url": canonical_url}
            for domain, canonical_url in websites_by_domain.items()
        ]
        dialect_name = db.get_bind().dialect.name
        if dialect_name == "postgresql":
            statement = insert(MasterWebsite).values(values)
        elif dialect_name == "sqlite":
            statement = sqlite_insert(MasterWebsite).values(values)
        else:
            existing = db.scalars(
                select(MasterWebsite).where(
                    MasterWebsite.domain.in_(websites_by_domain),
                )
            ).all()
            existing_by_domain = {
                website.domain: website for website in existing
            }
            for domain, canonical_url in websites_by_domain.items():
                website = existing_by_domain.get(domain)
                if website is None:
                    website = MasterWebsite(
                        domain=domain,
                        website_url=canonical_url,
                    )
                    db.add(website)
                else:
                    website.website_url = canonical_url
            db.flush()
            result = {
                website.domain: website.id
                for website in db.scalars(
                    select(MasterWebsite).where(
                        MasterWebsite.domain.in_(websites_by_domain),
                    )
                )
            }
            db.commit()
            return result

        statement = statement.on_conflict_do_update(
            index_elements=[MasterWebsite.domain],
            set_={"website_url": statement.excluded.website_url},
        ).returning(MasterWebsite.domain, MasterWebsite.id)
        result = dict(db.execute(statement).all())
        db.commit()
        return result
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_master_hypestat_succeeded_ids(
    master_website_ids: Iterable[UUID],
) -> set[UUID]:
    ids = set(master_website_ids)
    if not ids:
        return set()
    db = get_master_session()
    try:
        return set(
            db.scalars(
                select(MasterHypeStatProfile.master_website_id).where(
                    MasterHypeStatProfile.master_website_id.in_(ids),
                    MasterHypeStatProfile.status == "succeeded",
                    MasterHypeStatProfile.raw_payload.is_not(None),
                    MasterHypeStatProfile.raw_payload != JSON.NULL,
                )
            ).all()
        )
    finally:
        db.close()


def get_master_ahrefs_rated_ids(
    master_website_ids: Iterable[UUID],
) -> set[UUID]:
    ids = set(master_website_ids)
    if not ids:
        return set()
    db = get_master_session()
    try:
        return set(
            db.scalars(
                select(MasterAhrefsMetric.master_website_id).where(
                    MasterAhrefsMetric.master_website_id.in_(ids),
                )
            ).all()
        )
    finally:
        db.close()


def mark_master_hypestat_profiles_pending(
    master_website_ids: Iterable[UUID],
) -> None:
    ids = set(master_website_ids)
    if not ids:
        return
    db = get_master_session()
    try:
        existing_ids = set(
            db.scalars(
                select(MasterHypeStatProfile.master_website_id).where(
                    MasterHypeStatProfile.master_website_id.in_(ids),
                )
            ).all()
        )
        if existing_ids:
            db.execute(
                update(MasterHypeStatProfile)
                .where(
                    MasterHypeStatProfile.master_website_id.in_(existing_ids),
                )
                .values(status="pending", error=None)
            )
        db.add_all(
            MasterHypeStatProfile(
                master_website_id=master_website_id,
                status="pending",
            )
            for master_website_id in ids - existing_ids
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def update_master_website_analytics(
    master_website_id: UUID,
    key: str,
    value: object,
    *,
    tenant_db: Session | None = None,
) -> None:
    db = get_master_session()
    try:
        website = db.get(MasterWebsite, master_website_id)
        if website is None:
            raise LookupError(f"Master website {master_website_id} does not exist.")
        _apply_analytics(db, website, {key: value})
        db.commit()
        if key in {
            "ahrefs",
            "ahrefs_metrics",
            "ahrefs_domain_rating",
            "crawl",
            "crawls",
            "latest_crawl",
            "hypestat",
            "pagespeed_desktop",
            "pagespeed_mobile",
            "pagespeed_scans",
        }:
            from app.services.websites.website_analytics_index import (
                sync_website_analytics_indexes,
            )

            sync_website_analytics_indexes(
                [master_website_id],
                db=tenant_db,
            )
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _apply_analytics(
    db: Session,
    website: MasterWebsite,
    values: dict[str, object],
) -> None:
    for key, value in values.items():
        if key == "site" and isinstance(value, dict):
            _apply_site_fields(website, value)
        elif key in {
            "category",
            "page_type",
            "content_rating",
            "content_tags",
            "content_classification_manual",
            "site_topic",
            "language",
            "favicon_url",
            "ahrefs_domain_rating",
            "ahrefs_domain_rating_license_url",
            "ahrefs_domain_rating_fetched_at",
        }:
            setattr(website, key, value)
        elif key == "crawl" and isinstance(value, dict):
            _save_crawl(db, website, value)
        elif key == "crawls" and isinstance(value, dict):
            for crawl_id, crawl in value.items():
                if isinstance(crawl, dict):
                    _save_crawl(db, website, {**crawl, "id": crawl_id})
        elif key == "latest_crawl" and isinstance(value, dict):
            _save_crawl(db, website, value)
        elif key == "hypestat" and isinstance(value, dict):
            _save_hypestat(db, website, value)
        elif key == "pagespeed_scans" and isinstance(value, dict):
            for scan_id, scan in value.items():
                if isinstance(scan, dict):
                    _save_pagespeed(
                        db,
                        website,
                        {**scan, "id": scan_id},
                    )
        elif key in ("pagespeed_desktop", "pagespeed_mobile") and isinstance(
            value,
            dict,
        ):
            _save_pagespeed(db, website, value)
        elif key == "ahrefs_metrics" and isinstance(value, dict):
            for metric_id, metric in value.items():
                if isinstance(metric, dict):
                    _save_ahrefs(
                        db,
                        website,
                        {**metric, "id": metric_id},
                    )
        elif key == "ahrefs" and isinstance(value, dict):
            _apply_ahrefs_summary(website, value)
        elif key == "corpus" and isinstance(value, dict):
            _save_corpus(db, website, value)
        else:
            raise ValueError(f"Unsupported master analytics field {key!r}.")


def _apply_site_fields(website: MasterWebsite, values: dict[str, object]) -> None:
    field_map = {
        "category": "category",
        "page_type": "page_type",
        "content_rating": "content_rating",
        "content_tags": "content_tags",
        "content_classification_manual": "content_classification_manual",
        "site_topic": "site_topic",
        "language": "language",
        "favicon_url": "favicon_url",
        "ahrefs_domain_rating": "ahrefs_domain_rating",
        "ahrefs_domain_rating_license_url": "ahrefs_domain_rating_license_url",
        "ahrefs_domain_rating_fetched_at": "ahrefs_domain_rating_fetched_at",
    }
    for key, field in field_map.items():
        if key in values and values[key] is not None:
            setattr(website, field, values[key])


def _save_crawl(
    db: Session,
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    crawl_id = value.get("id")
    if not crawl_id:
        raise ValueError("A master crawl requires its crawl UUID.")
    crawl = db.get(MasterWebsiteCrawl, UUID(str(crawl_id)))
    if crawl is None:
        crawl = MasterWebsiteCrawl(
            id=UUID(str(crawl_id)),
            master_website_id=website.id,
            website_url=str(value.get("website_url") or website.website_url),
            source=str(value.get("source") or "crawler"),
            crawled_at=_datetime(value.get("crawled_at")) or datetime.now(timezone.utc),
        )
        db.add(crawl)
    crawl.master_website_id = website.id
    crawl.website_url = str(value.get("website_url") or website.website_url)
    crawl.source = str(value.get("source") or "crawler")
    crawl.page_data_object_key = _string(value.get("object_key")) or _string(
        value.get("page_data_object_key")
    )
    crawl.page_data_schema_version = _integer(
        value.get("schema_version") or value.get("page_data_schema_version")
    )
    crawl.crawled_at = _datetime(value.get("crawled_at")) or crawl.crawled_at


def _save_pagespeed(
    db: Session,
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    scan_id = value.get("id")
    if not scan_id:
        raise ValueError("A master PageSpeed scan requires its scan UUID.")
    scan = db.get(MasterPageSpeedScan, UUID(str(scan_id)))
    if scan is None:
        scanned_at = _datetime(value.get("scanned_at"))
        if scanned_at is None:
            raise ValueError("A master PageSpeed scan requires scanned_at.")
        scan = MasterPageSpeedScan(
            id=UUID(str(scan_id)),
            master_website_id=website.id,
            website_url=str(value.get("website_url") or website.website_url),
            strategy=str(value.get("strategy") or "desktop"),
            scanned_at=scanned_at,
        )
        db.add(scan)
    scores = value.get("category_scores")
    scores = scores if isinstance(scores, dict) else {}
    scan.master_website_id = website.id
    scan.website_url = str(value.get("website_url") or website.website_url)
    scan.strategy = str(value.get("strategy") or "desktop")
    scan.performance = _integer(scores.get("performance"))
    scan.accessibility = _integer(scores.get("accessibility"))
    scan.best_practices = _integer(
        scores.get("best-practices") or scores.get("best_practices")
    )
    scan.seo = _integer(scores.get("seo"))
    scan.scanned_at = _datetime(value.get("scanned_at")) or scan.scanned_at


def _save_hypestat(
    db: Session,
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    profile = db.get(MasterHypeStatProfile, website.id)
    if profile is None:
        profile = MasterHypeStatProfile(
            master_website_id=website.id,
            status=str(value.get("status") or "pending"),
        )
        db.add(profile)
    payload = value.get("payload")
    payload_dict = payload if isinstance(payload, dict) else None
    summary = _hypestat_summary(payload_dict)
    profile.status = str(value.get("status") or "pending")
    profile.monthly_visits = summary["monthly_visits"]
    profile.referring_domains = summary["referring_domains"]
    profile.global_rank = summary["global_rank"]
    profile.country = summary["country"]
    profile.backlink_countries = summary["backlink_countries"]
    profile.audience_countries = summary["audience_countries"]
    profile.raw_payload = deepcopy(payload_dict)
    profile.error = _string(value.get("error"))
    profile.checked_at = _datetime(value.get("checked_at"))
    profile.fetched_at = _datetime(value.get("fetched_at"))


def _hypestat_summary(payload: dict[str, object] | None) -> dict[str, object]:
    empty = {
        "monthly_visits": None,
        "referring_domains": None,
        "global_rank": None,
        "country": None,
        "backlink_countries": [],
        "audience_countries": [],
    }
    if payload is None:
        return empty
    entry = payload.get("entry")
    if not isinstance(entry, dict):
        entry = payload
    data = entry.get("data")
    if not isinstance(data, dict):
        return empty
    traffic = data.get("traffic")
    rank = data.get("rank")
    backlinks = data.get("backlinks")
    traffic = traffic if isinstance(traffic, dict) else {}
    rank = rank if isinstance(rank, dict) else {}
    backlinks = backlinks if isinstance(backlinks, dict) else {}
    country_rank = rank.get("country")
    country_rank = country_rank if isinstance(country_rank, dict) else {}
    backlink_countries = backlinks.get("by_country")
    backlink_countries = (
        [row for row in backlink_countries if isinstance(row, dict)]
        if isinstance(backlink_countries, list)
        else []
    )
    audience = traffic.get("countries")
    if isinstance(audience, list):
        audience_countries = [
            row.get("country") or row.get("name")
            if isinstance(row, dict)
            else row
            for row in audience
        ]
    else:
        audience_countries = []
    return {
        "monthly_visits": _integer(traffic.get("visits_monthly")),
        "referring_domains": _integer(backlinks.get("referring_domains")),
        "global_rank": _integer(rank.get("hypestat")),
        "country": _string(country_rank.get("country")),
        "backlink_countries": backlink_countries,
        "audience_countries": [
            country for country in audience_countries if isinstance(country, str)
        ],
    }


def _save_ahrefs(
    db: Session,
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    metric_id = value.get("id")
    snapshot = value.get("snapshot_date")
    fetched_at = _datetime(value.get("fetched_at"))
    if not fetched_at and isinstance(snapshot, str):
        fetched_at = _datetime(snapshot)
    if fetched_at is None:
        fetched_at = datetime.now(timezone.utc)
    if isinstance(snapshot, date):
        snapshot_date = snapshot
    elif isinstance(snapshot, str):
        snapshot_date = date.fromisoformat(snapshot[:10])
    else:
        snapshot_date = fetched_at.date()
    metric = (
        db.scalar(
            select(MasterAhrefsMetric).where(
                MasterAhrefsMetric.master_website_id == website.id,
                MasterAhrefsMetric.snapshot_date == snapshot_date,
            )
        )
        if snapshot_date
        else None
    )
    if metric is None:
        metric = MasterAhrefsMetric(
            id=UUID(str(metric_id)) if metric_id else uuid4(),
            master_website_id=website.id,
            snapshot_date=snapshot_date,
            domain_rating=float(value.get("domain_rating") or 0),
            license_url=str(
                value.get("license_url")
                or value.get("domain_rating_license_url")
                or ""
            ),
            fetched_at=fetched_at,
        )
        db.add(metric)
    metric.master_website_id = website.id
    metric.snapshot_date = snapshot_date
    metric.domain_rating = float(value.get("domain_rating") or 0)
    metric.license_url = str(
        value.get("license_url")
        or value.get("domain_rating_license_url")
        or ""
    )
    for field in (
        "organic_traffic",
        "organic_traffic_cost_cents",
        "organic_keywords",
        "backlinks_live",
        "backlinks_all_time",
        "refdomains_live",
        "refdomains_all_time",
    ):
        setattr(metric, field, _integer(value.get(field)))
    metric.fetched_at = fetched_at
    _apply_ahrefs_summary(website, value)


def _apply_ahrefs_summary(
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    rating = value.get("domain_rating")
    if rating is not None:
        website.ahrefs_domain_rating = float(rating)
    license_url = value.get("license_url") or value.get(
        "domain_rating_license_url"
    )
    if license_url is not None:
        website.ahrefs_domain_rating_license_url = str(license_url)
    fetched_at = _datetime(value.get("fetched_at"))
    if fetched_at is not None:
        website.ahrefs_domain_rating_fetched_at = fetched_at


def _save_corpus(
    db: Session,
    website: MasterWebsite,
    value: dict[str, object],
) -> None:
    computed_at = _datetime(value.get("computed_at")) or datetime.now(timezone.utc)
    analysis = db.get(MasterCorpusAnalysis, website.id)
    if analysis is None:
        analysis = MasterCorpusAnalysis(
            master_website_id=website.id,
            algorithm_version=_integer(value.get("algorithm_version")) or 0,
            computed_at=computed_at,
        )
        db.add(analysis)
    analysis.algorithm_version = _integer(value.get("algorithm_version")) or 0
    analysis.source_crawled_at = _datetime(value.get("source_crawled_at"))
    analysis.computed_at = computed_at
    db.execute(
        delete(MasterCorpusWord).where(
            MasterCorpusWord.master_website_id == website.id,
        )
    )
    words = value.get("words")
    if not isinstance(words, list):
        return
    for item in words:
        if not isinstance(item, dict):
            raise ValueError("Corpus words must be objects.")
        word = _string(item.get("word"))
        if not word:
            raise ValueError("Corpus word text is required.")
        db.add(
            MasterCorpusWord(
                master_website_id=website.id,
                word=word[:255],
                score=float(item.get("score") or 0),
                is_phrase=bool(item.get("is_phrase", False)),
            )
        )


def _crawl_data(crawl: MasterWebsiteCrawl) -> dict[str, object]:
    return {
        "id": str(crawl.id),
        "crawled_at": _iso(crawl.crawled_at),
        "source": crawl.source,
        "object_key": crawl.page_data_object_key,
        "schema_version": crawl.page_data_schema_version,
        "website_url": crawl.website_url,
    }


def _pagespeed_data(
    scan: MasterPageSpeedScan,
    *,
    include_strategy: bool = False,
) -> dict[str, object]:
    result: dict[str, object] = {
        "id": str(scan.id),
        "website_url": scan.website_url,
        "category_scores": {
            "performance": scan.performance,
            "accessibility": scan.accessibility,
            "best-practices": scan.best_practices,
            "seo": scan.seo,
        },
        "scanned_at": _iso(scan.scanned_at),
    }
    if include_strategy:
        result["strategy"] = scan.strategy
    else:
        result["strategy"] = scan.strategy
    return result


def _ahrefs_data(metric: MasterAhrefsMetric) -> dict[str, object]:
    return {
        "snapshot_date": metric.snapshot_date.isoformat(),
        "domain_rating": metric.domain_rating,
        "license_url": metric.license_url,
        "organic_traffic": metric.organic_traffic,
        "organic_traffic_cost_cents": metric.organic_traffic_cost_cents,
        "organic_keywords": metric.organic_keywords,
        "backlinks_live": metric.backlinks_live,
        "backlinks_all_time": metric.backlinks_all_time,
        "refdomains_live": metric.refdomains_live,
        "refdomains_all_time": metric.refdomains_all_time,
        "fetched_at": _iso(metric.fetched_at),
    }


def _datetime(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return None


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _integer(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _string(value: object) -> str | None:
    return value if isinstance(value, str) else None
