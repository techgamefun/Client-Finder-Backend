from datetime import date, datetime, timezone
from uuid import uuid4

from sqlalchemy import event, select, text

from app import master_database
from app.models import Website
from app.master_models import (
    MasterAhrefsMetric,
    MasterBase,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsite,
    MasterWebsiteCrawl,
)
from app.services.websites.master_websites import (
    get_master_analytics_by_ids,
    get_master_hypestat_succeeded_ids,
    get_master_registry_analytics_by_ids,
    get_or_create_master_website,
)
from app.services.websites.website_registry import upsert_website
from app.request_metrics import begin_request_metrics, reset_request_metrics
from conftest import (
    TestingMasterSessionLocal,
    TestingSessionLocal,
    master_test_engine,
)


def test_master_catalog_does_not_store_tenant_website_services():
    assert "master_website_services" not in MasterBase.metadata.tables


def test_master_database_queries_are_added_to_request_metrics(monkeypatch):
    monkeypatch.setattr(
        master_database.settings,
        "master_websites_db_url",
        "sqlite://",
    )
    master_database.dispose_master_engine()
    metrics, token = begin_request_metrics()
    try:
        with master_database.get_master_session() as db:
            db.execute(text("SELECT 1"))
    finally:
        reset_request_metrics(token)
        master_database.dispose_master_engine()

    assert metrics["master_sql_count"] == 1
    assert metrics["master_sql_duration_ms"] >= 0


def test_master_website_upsert_reuses_domain_and_merges_analytics(client):
    first_id = get_or_create_master_website(
        "example.com",
        "https://example.com/",
        {"category": "saas_corporate_marketing"},
    )
    second_id = get_or_create_master_website(
        "example.com",
        "https://example.com/",
        {"language": "en"},
    )

    assert first_id == second_id
    with TestingMasterSessionLocal() as db:
        website = db.scalar(
            select(MasterWebsite).where(MasterWebsite.domain == "example.com")
        )

    assert website is not None
    analytics = get_master_analytics_by_ids([first_id])[first_id]
    assert website.category == "saas_corporate_marketing"
    assert analytics["category"] == "saas_corporate_marketing"
    assert analytics["language"] == "en"


def test_master_analytics_queries_are_batched_for_multiple_websites(
    client,
):
    website_ids = [uuid4() for _ in range(3)]
    with TestingMasterSessionLocal() as db:
        db.add_all(
            [
                MasterWebsite(
                    id=website_id,
                    domain=f"batch-{index}.example",
                    website_url=f"https://batch-{index}.example/",
                )
                for index, website_id in enumerate(website_ids)
            ]
        )
        db.commit()

    statements = []

    def record_selects(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(master_test_engine, "before_cursor_execute", record_selects)
    try:
        analytics = get_master_analytics_by_ids(website_ids)
    finally:
        event.remove(master_test_engine, "before_cursor_execute", record_selects)

    assert set(analytics) == set(website_ids)
    assert len(statements) == 7


def test_hypestat_eligibility_distinguishes_json_null_payload(client):
    website_id = uuid4()
    with TestingMasterSessionLocal() as db:
        db.add(
            MasterWebsite(
                id=website_id,
                domain="hypestat-null.example",
                website_url="https://hypestat-null.example/",
            )
        )
        db.add(
            MasterHypeStatProfile(
                master_website_id=website_id,
                status="succeeded",
                raw_payload=None,
            )
        )
        db.commit()

    assert get_master_hypestat_succeeded_ids([website_id]) == set()

    with TestingMasterSessionLocal() as db:
        profile = db.get(MasterHypeStatProfile, website_id)
        assert profile is not None
        profile.raw_payload = {"result": "available"}
        db.commit()

    assert get_master_hypestat_succeeded_ids([website_id]) == {website_id}


def test_master_registry_analytics_loads_only_latest_summaries(client):
    website_id = uuid4()
    old_crawl_id = uuid4()
    latest_crawl_id = uuid4()
    old_scan_id = uuid4()
    latest_scan_id = uuid4()
    old_metric_id = uuid4()
    latest_metric_id = uuid4()
    crawled_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    scanned_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
    fetched_at = datetime(2026, 3, 1, tzinfo=timezone.utc)

    with TestingMasterSessionLocal() as db:
        db.add(
            MasterWebsite(
                id=website_id,
                domain="registry-summary.example",
                website_url="https://registry-summary.example/",
                category="saas_corporate_marketing",
                page_type="business_site",
                site_topic=["analytics"],
                language="en",
                favicon_url="https://registry-summary.example/favicon.ico",
            )
        )
        db.add_all(
            [
                MasterWebsiteCrawl(
                    id=old_crawl_id,
                    master_website_id=website_id,
                    website_url="https://registry-summary.example/old",
                    source="crawler",
                    crawled_at=crawled_at,
                ),
                MasterWebsiteCrawl(
                    id=latest_crawl_id,
                    master_website_id=website_id,
                    website_url="https://registry-summary.example/latest",
                    source="crawler",
                    crawled_at=crawled_at.replace(day=2),
                ),
                MasterPageSpeedScan(
                    id=old_scan_id,
                    master_website_id=website_id,
                    website_url="https://registry-summary.example/",
                    strategy="desktop",
                    performance=30,
                    scanned_at=scanned_at,
                ),
                MasterPageSpeedScan(
                    id=latest_scan_id,
                    master_website_id=website_id,
                    website_url="https://registry-summary.example/",
                    strategy="desktop",
                    performance=90,
                    scanned_at=scanned_at.replace(day=2),
                ),
                MasterAhrefsMetric(
                    id=old_metric_id,
                    master_website_id=website_id,
                    snapshot_date=date(2026, 2, 1),
                    domain_rating=20,
                    license_url="https://ahrefs.example/old",
                    fetched_at=fetched_at,
                ),
                MasterAhrefsMetric(
                    id=latest_metric_id,
                    master_website_id=website_id,
                    snapshot_date=date(2026, 3, 1),
                    domain_rating=80,
                    license_url="https://ahrefs.example/latest",
                    fetched_at=fetched_at.replace(day=2),
                ),
                MasterHypeStatProfile(
                    master_website_id=website_id,
                    status="succeeded",
                    raw_payload={
                        "entry": {
                            "data": {
                                "traffic": {"visits_monthly": 1000},
                            },
                        },
                    },
                ),
            ]
        )
        db.commit()

    statements = []

    def record_selects(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(master_test_engine, "before_cursor_execute", record_selects)
    try:
        analytics = get_master_registry_analytics_by_ids([website_id])
    finally:
        event.remove(master_test_engine, "before_cursor_execute", record_selects)

    website_analytics = analytics[website_id]
    assert len(statements) == 1
    assert website_analytics["latest_crawl"]["id"] == str(latest_crawl_id)
    assert website_analytics["pagespeed_desktop"]["id"] == str(latest_scan_id)
    assert website_analytics["ahrefs"]["domain_rating"] == 80
    assert website_analytics["hypestat"]["payload"]["entry"]["data"][
        "traffic"
    ]["visits_monthly"] == 1000
    assert "crawls" not in website_analytics
    assert "pagespeed_scans" not in website_analytics
    assert "ahrefs_metrics" not in website_analytics


def test_tenant_website_assignment_points_to_shared_master_record(client):
    with TestingSessionLocal() as db:
        website = upsert_website(db, "https://assigned.example/path")
        db.commit()
        tenant_website_id = website.id
        master_website_id = website.master_website_id

    with TestingSessionLocal() as db:
        tenant_website = db.get(Website, tenant_website_id)
    with TestingMasterSessionLocal() as db:
        master_website = db.get(MasterWebsite, master_website_id)

    assert tenant_website is not None
    assert master_website is not None
    assert tenant_website.master_website_id == master_website.id
    assert master_website.domain == "assigned.example"


def test_website_list_uses_shared_master_analytics(client):
    scan_id = uuid4()
    with TestingSessionLocal() as db:
        website = upsert_website(db, "https://shared-analytics.example/")
        website.page_type = "tenant_copy"
        website_id = website.id
        get_or_create_master_website(
            website.domain,
            website.website_url,
            {
                "page_type": "business_site",
                "site_topic": ["consulting"],
                "pagespeed_desktop": {
                    "id": str(scan_id),
                    "website_url": website.website_url,
                    "category_scores": {
                        "performance": 95,
                        "accessibility": 90,
                        "best-practices": 100,
                        "seo": 98,
                    },
                    "scanned_at": "2026-11-14T00:00:00+00:00",
                },
                "ahrefs": {
                    "domain_rating": 42.0,
                    "license_url": "https://ahrefs.example/license",
                    "fetched_at": "2026-11-14T00:00:00+00:00",
                },
            },
        )
        db.commit()

    response = client.get("/api/v1/websites")

    assert response.status_code == 200
    result = next(
        item
        for item in response.json()
        if item["id"] == str(website_id)
    )
    assert result["page_type"] == "business_site"
    assert result["ahrefs_domain_rating"] == 42.0
    assert result["pagespeed_desktop"]["id"] == str(scan_id)
    with TestingMasterSessionLocal() as db:
        scan = db.get(MasterPageSpeedScan, scan_id)
    assert scan is not None
    assert scan.performance == 95
    assert scan.best_practices == 100
    detail_response = client.get(f"/api/v1/websites/{website_id}")
    assert detail_response.status_code == 200
    detail = detail_response.json()
    assert detail["master_analytics_data"]["site_topic"] == ["consulting"]
    assert detail["pagespeed_scans"][0]["id"] == str(scan_id)
