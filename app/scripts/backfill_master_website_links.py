import json
from collections import defaultdict
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from app.database import engine
from app.master_database import get_master_session
from app.master_models import (
    MasterAhrefsMetric,
    MasterCorpusAnalysis,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsiteCrawl,
)
from app.services.websites.master_websites import get_or_create_master_website
from app.services.normalization import normalize_domain
from sqlalchemy import select


_LEGACY_ANALYTICS_TABLES = {
    "website_crawls",
    "pagespeed_scans",
    "website_hypestat_profiles",
    "website_ahrefs_metrics",
    "website_corpus_analyses",
}


def _json_value(value: Any) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        return json.loads(value)
    return value


def backfill_master_website_links(batch_size: int = 100) -> int:
    if batch_size < 1:
        raise ValueError("batch_size must be positive.")

    inspector = sa.inspect(engine)
    table_names = set(inspector.get_table_names())
    if not table_names.intersection(_LEGACY_ANALYTICS_TABLES):
        return 0
    website_columns = {
        column["name"] for column in inspector.get_columns("websites")
    }
    if "master_website_id" not in website_columns:
        raise RuntimeError(
            "Apply the tenant website-to-master link migration before "
            "backfilling shared analytics."
        )

    analytics_by_master: dict[UUID, dict[str, Any]] = defaultdict(dict)
    websites_by_master: dict[UUID, tuple[str, str]] = {}
    master_ids_by_domain: dict[str, UUID] = {}
    with engine.begin() as connection:
        websites = connection.execute(
            sa.text(
                "SELECT id, domain, website_url, master_website_id, category, "
                "page_type, site_topic, language, favicon_url, "
                "ahrefs_domain_rating, ahrefs_domain_rating_license_url, "
                "ahrefs_domain_rating_fetched_at FROM websites "
                "ORDER BY domain, id"
            )
        ).mappings().all()
        master_ids_by_website: dict[UUID, UUID] = {}
        for start in range(0, len(websites), batch_size):
            for website in websites[start : start + batch_size]:
                analytics = {
                    "site": {
                        "category": website["category"],
                        "page_type": website["page_type"],
                        "site_topic": _json_value(website["site_topic"]) or [],
                        "language": website["language"],
                        "favicon_url": website["favicon_url"],
                        "ahrefs_domain_rating": website["ahrefs_domain_rating"],
                        "ahrefs_domain_rating_license_url": (
                            website["ahrefs_domain_rating_license_url"]
                        ),
                        "ahrefs_domain_rating_fetched_at": (
                            website["ahrefs_domain_rating_fetched_at"]
                        ),
                    },
                }
                master_id = get_or_create_master_website(
                    website["domain"],
                    website["website_url"],
                )
                tenant_id = website["id"]
                master_ids_by_website[tenant_id] = master_id
                master_ids_by_domain[website["domain"]] = master_id
                websites_by_master[master_id] = (
                    website["domain"],
                    website["website_url"],
                )
                analytics_by_master[master_id].update(analytics)
                if website["master_website_id"] != master_id:
                    connection.execute(
                        sa.text(
                            "UPDATE websites SET master_website_id = :master_id "
                            "WHERE id = :website_id"
                        ),
                        {"master_id": master_id, "website_id": tenant_id},
                    )

        if "website_crawls" in table_names:
            for row in connection.execute(
                sa.text(
                    "SELECT c.id, c.website_url, c.source, "
                    "c.page_data_object_key, c.page_data_schema_version, "
                    "c.crawled_at FROM website_crawls c "
                    "ORDER BY c.crawled_at, c.id"
                )
            ).mappings():
                domain = normalize_domain(row["website_url"])
                master_id = master_ids_by_domain.get(domain or "")
                if master_id is None:
                    continue
                crawls = analytics_by_master[master_id].setdefault(
                    "crawls",
                    {},
                )
                crawls[str(row["id"])] = {
                    "id": str(row["id"]),
                    "website_url": row["website_url"],
                    "source": row["source"],
                    "object_key": row["page_data_object_key"],
                    "schema_version": row["page_data_schema_version"],
                    "crawled_at": row["crawled_at"],
                }

        if "pagespeed_scans" in table_names:
            for row in connection.execute(
                sa.text(
                    "SELECT s.id, s.website_url, s.strategy, "
                    "s.category_scores, s.scanned_at, s.website_id "
                    "FROM pagespeed_scans s ORDER BY s.scanned_at, s.id"
                )
            ).mappings():
                master_id = master_ids_by_website.get(row["website_id"])
                if master_id is None:
                    continue
                scans = analytics_by_master[master_id].setdefault(
                    "pagespeed_scans",
                    {},
                )
                scans[str(row["id"])] = {
                    "id": str(row["id"]),
                    "website_url": row["website_url"],
                    "strategy": row["strategy"],
                    "category_scores": _json_value(row["category_scores"]) or {},
                    "scanned_at": row["scanned_at"],
                }

        if "website_hypestat_profiles" in table_names:
            for row in connection.execute(
                sa.text(
                    "SELECT p.website_id, p.status, p.payload, p.error, "
                    "p.checked_at, p.fetched_at "
                    "FROM website_hypestat_profiles p "
                    "ORDER BY p.checked_at, p.website_id"
                )
            ).mappings():
                master_id = master_ids_by_website.get(row["website_id"])
                if master_id is None:
                    continue
                analytics_by_master[master_id]["hypestat"] = {
                    "status": row["status"],
                    "payload": _json_value(row["payload"]),
                    "error": row["error"],
                    "checked_at": row["checked_at"],
                    "fetched_at": row["fetched_at"],
                }

        if "website_ahrefs_metrics" in table_names:
            for row in connection.execute(
                sa.text(
                    "SELECT id, website_id, snapshot_date, domain_rating, "
                    "domain_rating_license_url, organic_traffic, "
                    "organic_traffic_cost_cents, organic_keywords, "
                    "backlinks_live, backlinks_all_time, refdomains_live, "
                    "refdomains_all_time, fetched_at "
                    "FROM website_ahrefs_metrics ORDER BY fetched_at, id"
                )
            ).mappings():
                master_id = master_ids_by_website.get(row["website_id"])
                if master_id is None:
                    continue
                metrics = analytics_by_master[master_id].setdefault(
                    "ahrefs_metrics",
                    {},
                )
                metrics[str(row["id"])] = {
                    "id": str(row["id"]),
                    "snapshot_date": row["snapshot_date"],
                    "domain_rating": row["domain_rating"],
                    "license_url": row["domain_rating_license_url"],
                    "organic_traffic": row["organic_traffic"],
                    "organic_traffic_cost_cents": (
                        row["organic_traffic_cost_cents"]
                    ),
                    "organic_keywords": row["organic_keywords"],
                    "backlinks_live": row["backlinks_live"],
                    "backlinks_all_time": row["backlinks_all_time"],
                    "refdomains_live": row["refdomains_live"],
                    "refdomains_all_time": row["refdomains_all_time"],
                    "fetched_at": row["fetched_at"],
                }

        if "website_corpus_analyses" in table_names:
            for row in connection.execute(
                sa.text(
                    "SELECT website_id, words, algorithm_version, "
                    "source_crawled_at, computed_at "
                    "FROM website_corpus_analyses ORDER BY computed_at"
                )
            ).mappings():
                master_id = master_ids_by_website.get(row["website_id"])
                if master_id is None:
                    continue
                analytics_by_master[master_id]["corpus"] = {
                    "words": _json_value(row["words"]) or [],
                    "algorithm_version": row["algorithm_version"],
                    "source_crawled_at": row["source_crawled_at"],
                    "computed_at": row["computed_at"],
                }

    for master_id, analytics in analytics_by_master.items():
        domain, website_url = websites_by_master[master_id]
        get_or_create_master_website(
            domain,
            website_url,
            analytics,
        )
    _verify_backfill(
        table_names,
        master_ids_by_website,
        master_ids_by_domain.values(),
    )
    return len(master_ids_by_website)


def _verify_backfill(
    tenant_tables: set[str],
    master_ids_by_website: dict[UUID, UUID],
    master_website_ids,
) -> None:
    ids = set(master_website_ids)
    tenant = engine.connect()
    master = get_master_session()
    try:
        if "website_crawls" in tenant_tables:
            crawl_ids = set(
                tenant.execute(sa.text("SELECT id FROM website_crawls")).scalars()
            )
            copied = set(
                master.scalars(
                    select(MasterWebsiteCrawl.id).where(
                        MasterWebsiteCrawl.id.in_(crawl_ids),
                    )
                )
            )
            if copied != crawl_ids:
                raise RuntimeError(
                    "Crawl backfill verification failed: "
                    f"{len(crawl_ids - copied)} tenant crawl rows are missing."
                )
        if "pagespeed_scans" in tenant_tables:
            scan_ids = set(
                tenant.execute(sa.text("SELECT id FROM pagespeed_scans")).scalars()
            )
            copied = set(
                master.scalars(
                    select(MasterPageSpeedScan.id).where(
                        MasterPageSpeedScan.id.in_(scan_ids),
                    )
                )
            )
            if copied != scan_ids:
                raise RuntimeError(
                    "PageSpeed backfill verification failed: "
                    f"{len(scan_ids - copied)} tenant scans are missing."
                )
        if "website_hypestat_profiles" in tenant_tables:
            profile_ids = {
                master_ids_by_website[website_id]
                for website_id in tenant.execute(
                    sa.text("SELECT website_id FROM website_hypestat_profiles")
                ).scalars()
                if website_id in master_ids_by_website
            }
            copied = set(
                master.scalars(
                    select(MasterHypeStatProfile.master_website_id).where(
                        MasterHypeStatProfile.master_website_id.in_(profile_ids),
                    )
                )
            )
            if copied != profile_ids:
                raise RuntimeError(
                    "HypeStat backfill verification failed: "
                    f"{len(profile_ids - copied)} master profiles are missing."
                )
        if "website_corpus_analyses" in tenant_tables:
            corpus_ids = {
                master_ids_by_website[website_id]
                for website_id in tenant.execute(
                    sa.text("SELECT website_id FROM website_corpus_analyses")
                ).scalars()
                if website_id in master_ids_by_website
            }
            copied = set(
                master.scalars(
                    select(MasterCorpusAnalysis.master_website_id).where(
                        MasterCorpusAnalysis.master_website_id.in_(corpus_ids),
                    )
                )
            )
            if copied != corpus_ids:
                raise RuntimeError(
                    "Corpus backfill verification failed: "
                    f"{len(corpus_ids - copied)} master analyses are missing."
                )
        if "website_ahrefs_metrics" in tenant_tables:
            snapshots = {
                (
                    master_ids_by_website[website_id],
                    snapshot_date,
                )
                for website_id, snapshot_date in tenant.execute(
                    sa.text(
                        "SELECT website_id, snapshot_date "
                        "FROM website_ahrefs_metrics"
                    )
                )
                if website_id in master_ids_by_website
            }
            copied = {
                (metric.master_website_id, metric.snapshot_date)
                for metric in master.scalars(
                    select(MasterAhrefsMetric).where(
                        MasterAhrefsMetric.master_website_id.in_(ids),
                    )
                )
            }
            if not snapshots.issubset(copied):
                raise RuntimeError(
                    "Ahrefs backfill verification failed: "
                    f"{len(snapshots - copied)} website snapshots are missing."
                )
    finally:
        tenant.close()
        master.close()


if __name__ == "__main__":
    print(f"Backfilled {backfill_master_website_links()} tenant websites.")
