"""move existing master JSON analytics into relational tables

Revision ID: 0003_move_master_json_analytics
Revises: 0002_normalize_master_analytics
Create Date: 2026-12-05
"""

import json
from datetime import date, datetime, timezone
from typing import Any, Sequence, Union
from uuid import UUID, uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0003_move_master_json_analytics"
down_revision: Union[str, Sequence[str], None] = "0002_normalize_master_analytics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _upsert_crawl(connection, website_id, website_url, crawl_id, value) -> None:
    if not isinstance(value, dict):
        return
    identifier = UUID(str(value.get("id") or crawl_id))
    crawled_at = _dt(value.get("crawled_at"))
    if crawled_at is None:
        return
    connection.execute(
        sa.text(
            """
            INSERT INTO master_website_crawls (
                id, master_website_id, website_url, source,
                page_data_object_key, page_data_schema_version, crawled_at
            ) VALUES (
                :id, :website_id, :website_url, :source,
                :object_key, :schema_version, :crawled_at
            )
            ON CONFLICT (id) DO UPDATE SET
                master_website_id = EXCLUDED.master_website_id,
                website_url = EXCLUDED.website_url,
                source = EXCLUDED.source,
                page_data_object_key = EXCLUDED.page_data_object_key,
                page_data_schema_version = EXCLUDED.page_data_schema_version,
                crawled_at = EXCLUDED.crawled_at
            """
        ),
        {
            "id": identifier,
            "website_id": website_id,
            "website_url": value.get("website_url") or website_url,
            "source": value.get("source") or "crawler",
            "object_key": value.get("object_key")
            or value.get("page_data_object_key"),
            "schema_version": value.get("schema_version")
            or value.get("page_data_schema_version"),
            "crawled_at": crawled_at,
        },
    )


def _upsert_scan(connection, website_id, website_url, scan_id, value) -> None:
    if not isinstance(value, dict):
        return
    identifier = UUID(str(value.get("id") or scan_id))
    scanned_at = _dt(value.get("scanned_at"))
    scores = value.get("category_scores")
    if scanned_at is None or not isinstance(scores, dict):
        return
    connection.execute(
        sa.text(
            """
            INSERT INTO master_pagespeed_scans (
                id, master_website_id, website_url, strategy, performance,
                accessibility, best_practices, seo, scanned_at
            ) VALUES (
                :id, :website_id, :website_url, :strategy, :performance,
                :accessibility, :best_practices, :seo, :scanned_at
            )
            ON CONFLICT (id) DO UPDATE SET
                master_website_id = EXCLUDED.master_website_id,
                website_url = EXCLUDED.website_url,
                strategy = EXCLUDED.strategy,
                performance = EXCLUDED.performance,
                accessibility = EXCLUDED.accessibility,
                best_practices = EXCLUDED.best_practices,
                seo = EXCLUDED.seo,
                scanned_at = EXCLUDED.scanned_at
            """
        ),
        {
            "id": identifier,
            "website_id": website_id,
            "website_url": value.get("website_url") or website_url,
            "strategy": value.get("strategy") or "desktop",
            "performance": _int(scores.get("performance")),
            "accessibility": _int(scores.get("accessibility")),
            "best_practices": _int(
                scores.get("best-practices", scores.get("best_practices"))
            ),
            "seo": _int(scores.get("seo")),
            "scanned_at": scanned_at,
        },
    )


def _upsert_hypestat(connection, website_id, value) -> None:
    if not isinstance(value, dict):
        return
    payload = value.get("payload")
    entry = payload.get("entry") if isinstance(payload, dict) else None
    if not isinstance(entry, dict):
        entry = payload
    data = entry.get("data") if isinstance(entry, dict) else None
    data = data if isinstance(data, dict) else {}
    traffic = data.get("traffic")
    traffic = traffic if isinstance(traffic, dict) else {}
    rank = data.get("rank")
    rank = rank if isinstance(rank, dict) else {}
    backlinks = data.get("backlinks")
    backlinks = backlinks if isinstance(backlinks, dict) else {}
    country_rank = rank.get("country")
    country_rank = country_rank if isinstance(country_rank, dict) else {}
    connection.execute(
        sa.text(
            """
            INSERT INTO master_hypestat_profiles (
                master_website_id, status, monthly_visits, referring_domains,
                global_rank, country, backlink_countries, audience_countries,
                raw_payload, error, checked_at, fetched_at, updated_at
            ) VALUES (
                :website_id, :status, :visits, :refdomains, :global_rank,
                :country, :backlink_countries, :audience_countries,
                :payload, :error, :checked_at, :fetched_at, now()
            )
            ON CONFLICT (master_website_id) DO UPDATE SET
                status = EXCLUDED.status,
                monthly_visits = EXCLUDED.monthly_visits,
                referring_domains = EXCLUDED.referring_domains,
                global_rank = EXCLUDED.global_rank,
                country = EXCLUDED.country,
                backlink_countries = EXCLUDED.backlink_countries,
                audience_countries = EXCLUDED.audience_countries,
                raw_payload = EXCLUDED.raw_payload,
                error = EXCLUDED.error,
                checked_at = EXCLUDED.checked_at,
                fetched_at = EXCLUDED.fetched_at,
                updated_at = now()
            """
        ),
        {
            "website_id": website_id,
            "status": value.get("status") or "pending",
            "visits": _int(traffic.get("visits_monthly")),
            "refdomains": _int(backlinks.get("referring_domains")),
            "global_rank": _int(rank.get("hypestat")),
            "country": country_rank.get("country"),
            "backlink_countries": backlinks.get("by_country"),
            "audience_countries": traffic.get("countries"),
            "payload": payload,
            "error": value.get("error"),
            "checked_at": _dt(value.get("checked_at")),
            "fetched_at": _dt(value.get("fetched_at")),
        },
    )


def _upsert_ahrefs(connection, website_id, metric_id, value) -> None:
    if not isinstance(value, dict):
        return
    fetched_at = _dt(value.get("fetched_at"))
    if fetched_at is None:
        fetched_at = datetime.now(timezone.utc)
    snapshot = value.get("snapshot_date")
    snapshot_date = (
        date.fromisoformat(snapshot[:10])
        if isinstance(snapshot, str)
        else fetched_at.date()
    )
    connection.execute(
        sa.text(
            """
            INSERT INTO master_ahrefs_metrics (
                id, master_website_id, snapshot_date, domain_rating,
                license_url, organic_traffic, organic_traffic_cost_cents,
                organic_keywords, backlinks_live, backlinks_all_time,
                refdomains_live, refdomains_all_time, fetched_at
            ) VALUES (
                :id, :website_id, :snapshot_date, :domain_rating,
                :license_url, :organic_traffic, :organic_traffic_cost_cents,
                :organic_keywords, :backlinks_live, :backlinks_all_time,
                :refdomains_live, :refdomains_all_time, :fetched_at
            )
            ON CONFLICT (master_website_id, snapshot_date) DO UPDATE SET
                domain_rating = EXCLUDED.domain_rating,
                license_url = EXCLUDED.license_url,
                organic_traffic = EXCLUDED.organic_traffic,
                organic_traffic_cost_cents = EXCLUDED.organic_traffic_cost_cents,
                organic_keywords = EXCLUDED.organic_keywords,
                backlinks_live = EXCLUDED.backlinks_live,
                backlinks_all_time = EXCLUDED.backlinks_all_time,
                refdomains_live = EXCLUDED.refdomains_live,
                refdomains_all_time = EXCLUDED.refdomains_all_time,
                fetched_at = EXCLUDED.fetched_at
            """
        ),
        {
            "id": UUID(str(value.get("id") or metric_id or uuid4())),
            "website_id": website_id,
            "snapshot_date": snapshot_date,
            "domain_rating": float(value.get("domain_rating") or 0),
            "license_url": value.get("license_url")
            or value.get("domain_rating_license_url")
            or "",
            "organic_traffic": _int(value.get("organic_traffic")),
            "organic_traffic_cost_cents": _int(
                value.get("organic_traffic_cost_cents")
            ),
            "organic_keywords": _int(value.get("organic_keywords")),
            "backlinks_live": _int(value.get("backlinks_live")),
            "backlinks_all_time": _int(value.get("backlinks_all_time")),
            "refdomains_live": _int(value.get("refdomains_live")),
            "refdomains_all_time": _int(value.get("refdomains_all_time")),
            "fetched_at": fetched_at,
        },
    )


def _migrate_existing_analytics(connection) -> None:
    master_websites = sa.table(
        "master_websites",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("website_url", sa.String()),
        sa.column("analytics_data", sa.JSON()),
    )
    rows = connection.execute(
        sa.select(
            master_websites.c.id,
            master_websites.c.website_url,
            master_websites.c.analytics_data,
        )
    ).mappings()
    for row in rows:
        website_id = row["id"]
        website_url = row["website_url"]
        analytics = row["analytics_data"] or {}
        if not isinstance(analytics, dict):
            continue
        site = analytics.get("site")
        site = site if isinstance(site, dict) else {}
        updates: dict[str, Any] = {}
        for key in (
            "category",
            "page_type",
            "site_topic",
            "language",
            "favicon_url",
            "ahrefs_domain_rating",
            "ahrefs_domain_rating_license_url",
        ):
            value = analytics.get(key, site.get(key))
            if value is not None:
                updates[key] = value
        rating_time = _dt(
            analytics.get("ahrefs_domain_rating_fetched_at")
            or site.get("ahrefs_domain_rating_fetched_at")
        )
        if rating_time is not None:
            updates["ahrefs_domain_rating_fetched_at"] = rating_time
        if updates:
            assignments = ", ".join(f"{key} = :{key}" for key in updates)
            connection.execute(
                sa.text(f"UPDATE master_websites SET {assignments} WHERE id = :id"),
                {**updates, "id": website_id},
            )

        crawls = analytics.get("crawls")
        if isinstance(crawls, dict):
            for crawl_id, crawl in crawls.items():
                _upsert_crawl(
                    connection,
                    website_id,
                    website_url,
                    crawl_id,
                    crawl,
                )
        crawl = analytics.get("crawl")
        if isinstance(crawl, dict):
            _upsert_crawl(
                connection,
                website_id,
                website_url,
                crawl.get("id"),
                crawl,
            )
        if not isinstance(crawls, dict) and isinstance(
            analytics.get("latest_crawl"),
            dict,
        ):
            latest = analytics["latest_crawl"]
            _upsert_crawl(
                connection,
                website_id,
                website_url,
                latest.get("id") or uuid4(),
                latest,
            )

        scans = analytics.get("pagespeed_scans")
        if isinstance(scans, dict):
            for scan_id, scan in scans.items():
                _upsert_scan(connection, website_id, website_url, scan_id, scan)
        for strategy in ("desktop", "mobile"):
            scan = analytics.get(f"pagespeed_{strategy}")
            if isinstance(scan, dict):
                scan = {**scan, "strategy": strategy}
                _upsert_scan(
                    connection,
                    website_id,
                    website_url,
                    scan.get("id"),
                    scan,
                )

        hypestat = analytics.get("hypestat")
        if isinstance(hypestat, dict):
            _upsert_hypestat(connection, website_id, hypestat)

        ahrefs = analytics.get("ahrefs_metrics")
        if isinstance(ahrefs, dict):
            for metric_id, metric in ahrefs.items():
                _upsert_ahrefs(connection, website_id, metric_id, metric)
        rating = analytics.get("ahrefs")
        if isinstance(rating, dict) and rating.get("domain_rating") is not None:
            _upsert_ahrefs(connection, website_id, None, rating)

        corpus = analytics.get("corpus")
        if isinstance(corpus, dict):
            computed_at = _dt(corpus.get("computed_at"))
            if computed_at is not None:
                connection.execute(
                    sa.text(
                        """
                        INSERT INTO master_corpus_analyses (
                            master_website_id, algorithm_version,
                            source_crawled_at, computed_at
                        ) VALUES (:website_id, :version, :source, :computed)
                        ON CONFLICT (master_website_id) DO UPDATE SET
                            algorithm_version = EXCLUDED.algorithm_version,
                            source_crawled_at = EXCLUDED.source_crawled_at,
                            computed_at = EXCLUDED.computed_at
                        """
                    ),
                    {
                        "website_id": website_id,
                        "version": _int(corpus.get("algorithm_version")) or 0,
                        "source": _dt(corpus.get("source_crawled_at")),
                        "computed": computed_at,
                    },
                )
                connection.execute(
                    sa.text(
                        "DELETE FROM master_corpus_words "
                        "WHERE master_website_id = :website_id"
                    ),
                    {"website_id": website_id},
                )
                words = corpus.get("words")
                if isinstance(words, list):
                    for item in words:
                        if isinstance(item, dict) and isinstance(
                            item.get("word"),
                            str,
                        ):
                            connection.execute(
                                sa.text(
                                    """
                                    INSERT INTO master_corpus_words (
                                        master_website_id, word, score, is_phrase
                                    ) VALUES (
                                        :website_id, :word, :score, :is_phrase
                                    )
                                    ON CONFLICT (master_website_id, word)
                                    DO UPDATE SET score = EXCLUDED.score,
                                        is_phrase = EXCLUDED.is_phrase
                                    """
                                ),
                                {
                                    "website_id": website_id,
                                    "word": item["word"][:255],
                                    "score": float(item.get("score") or 0),
                                    "is_phrase": bool(item.get("is_phrase")),
                                },
                            )

def upgrade() -> None:
    connection = op.get_bind()
    _migrate_existing_analytics(connection)
    op.drop_column("master_websites", "analytics_data")


def _json_value(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _restore_legacy_analytics(connection) -> None:
    websites = connection.execute(
        sa.text(
            "SELECT id, category, page_type, site_topic, language, favicon_url, "
            "ahrefs_domain_rating, ahrefs_domain_rating_license_url, "
            "ahrefs_domain_rating_fetched_at FROM master_websites"
        )
    ).mappings()
    for website in websites:
        website_id = website["id"]
        analytics: dict[str, Any] = {
            key: _json_value(website[key])
            for key in (
                "category",
                "page_type",
                "site_topic",
                "language",
                "favicon_url",
                "ahrefs_domain_rating",
                "ahrefs_domain_rating_license_url",
                "ahrefs_domain_rating_fetched_at",
            )
            if website[key] is not None
        }
        analytics["site"] = dict(analytics)
        crawl_rows = connection.execute(
            sa.text(
                "SELECT id, website_url, source, page_data_object_key, "
                "page_data_schema_version, crawled_at FROM master_website_crawls "
                "WHERE master_website_id = :website_id "
                "ORDER BY crawled_at, id"
            ),
            {"website_id": website_id},
        ).mappings()
        crawls = {
            str(row["id"]): {
                "id": str(row["id"]),
                "website_url": row["website_url"],
                "source": row["source"],
                "object_key": row["page_data_object_key"],
                "schema_version": row["page_data_schema_version"],
                "crawled_at": _json_value(row["crawled_at"]),
            }
            for row in crawl_rows
        }
        if crawls:
            analytics["crawls"] = crawls
            latest_crawl = next(reversed(crawls.values()))
            analytics["crawl"] = latest_crawl
            analytics["latest_crawl"] = latest_crawl

        scan_rows = connection.execute(
            sa.text(
                "SELECT id, website_url, strategy, performance, accessibility, "
                "best_practices, seo, scanned_at FROM master_pagespeed_scans "
                "WHERE master_website_id = :website_id "
                "ORDER BY scanned_at, id"
            ),
            {"website_id": website_id},
        ).mappings()
        scans: dict[str, Any] = {}
        latest_scans: dict[str, Any] = {}
        for row in scan_rows:
            scan = {
                "id": str(row["id"]),
                "website_url": row["website_url"],
                "strategy": row["strategy"],
                "category_scores": {
                    "performance": row["performance"],
                    "accessibility": row["accessibility"],
                    "best-practices": row["best_practices"],
                    "seo": row["seo"],
                },
                "scanned_at": _json_value(row["scanned_at"]),
            }
            scans[str(row["id"])] = scan
            latest_scans[row["strategy"]] = scan
        if scans:
            analytics["pagespeed_scans"] = scans
            for strategy, scan in latest_scans.items():
                analytics[f"pagespeed_{strategy}"] = scan

        profile = connection.execute(
            sa.text(
                "SELECT status, raw_payload, error, checked_at, fetched_at "
                "FROM master_hypestat_profiles "
                "WHERE master_website_id = :website_id"
            ),
            {"website_id": website_id},
        ).mappings().first()
        if profile is not None:
            analytics["hypestat"] = {
                "status": profile["status"],
                "payload": profile["raw_payload"],
                "error": profile["error"],
                "checked_at": _json_value(profile["checked_at"]),
                "fetched_at": _json_value(profile["fetched_at"]),
            }

        metric_rows = connection.execute(
            sa.text(
                "SELECT id, snapshot_date, domain_rating, license_url, "
                "organic_traffic, organic_traffic_cost_cents, organic_keywords, "
                "backlinks_live, backlinks_all_time, refdomains_live, "
                "refdomains_all_time, fetched_at FROM master_ahrefs_metrics "
                "WHERE master_website_id = :website_id "
                "ORDER BY fetched_at, id"
            ),
            {"website_id": website_id},
        ).mappings()
        metrics = {}
        for row in metric_rows:
            metrics[str(row["id"])] = {
                "id": str(row["id"]),
                "snapshot_date": _json_value(row["snapshot_date"]),
                "domain_rating": row["domain_rating"],
                "license_url": row["license_url"],
                "organic_traffic": row["organic_traffic"],
                "organic_traffic_cost_cents": row["organic_traffic_cost_cents"],
                "organic_keywords": row["organic_keywords"],
                "backlinks_live": row["backlinks_live"],
                "backlinks_all_time": row["backlinks_all_time"],
                "refdomains_live": row["refdomains_live"],
                "refdomains_all_time": row["refdomains_all_time"],
                "fetched_at": _json_value(row["fetched_at"]),
            }
        if metrics:
            analytics["ahrefs_metrics"] = metrics
            latest_metric = next(reversed(metrics.values()))
            analytics["ahrefs"] = {
                "domain_rating": latest_metric["domain_rating"],
                "license_url": latest_metric["license_url"],
                "fetched_at": latest_metric["fetched_at"],
            }

        corpus = connection.execute(
            sa.text(
                "SELECT algorithm_version, source_crawled_at, computed_at "
                "FROM master_corpus_analyses "
                "WHERE master_website_id = :website_id"
            ),
            {"website_id": website_id},
        ).mappings().first()
        if corpus is not None:
            words = connection.execute(
                sa.text(
                    "SELECT word, score, is_phrase FROM master_corpus_words "
                    "WHERE master_website_id = :website_id ORDER BY word"
                ),
                {"website_id": website_id},
            ).mappings()
            analytics["corpus"] = {
                "words": [dict(word) for word in words],
                "algorithm_version": corpus["algorithm_version"],
                "source_crawled_at": _json_value(corpus["source_crawled_at"]),
                "computed_at": _json_value(corpus["computed_at"]),
            }

        connection.execute(
            sa.text(
                "UPDATE master_websites SET analytics_data = "
                "CAST(:analytics_data AS JSONB) WHERE id = :website_id"
            ),
            {
                "website_id": website_id,
                "analytics_data": json.dumps(analytics),
            },
        )


def downgrade() -> None:
    op.add_column(
        "master_websites",
        sa.Column(
            "analytics_data",
            postgresql.JSONB(),
            server_default=sa.text("'{}'"),
            nullable=False,
        ),
    )
    _restore_legacy_analytics(op.get_bind())
