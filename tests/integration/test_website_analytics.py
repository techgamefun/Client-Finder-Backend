from datetime import datetime, timedelta, timezone
from uuid import uuid4

from conftest import (
    TestingMasterSessionLocal,
    TestingSessionLocal,
    WebsiteCrawl,
)
from app.master_models import (
    MasterCorpusAnalysis,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterCorpusWord,
    MasterWebsite,
)
from app.models import SearchKeyword, Website, WebsiteAnalyticsSnapshot
from app.services.websites import master_websites
from app.services.websites.website_analytics_snapshots import (
    process_next_website_analytics_refresh,
)


def test_website_analytics_aggregates_all_sites_and_latest_pagespeed(
    client,
    monkeypatch,
):
    monkeypatch.setattr(master_websites, "ANALYTICS_QUERY_BATCH_SIZE", 1)
    now = datetime.now(timezone.utc)
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(
            website_url="https://crawled.example/",
            crawled_at=now,
        )
        db.add(crawl)
        db.flush()
        uncrawled = Website(
            website_url="https://uncrawled.example/",
            domain="uncrawled.example",
            status="new",
            category=None,
            page_type=None,
            discovery_source="manual",
            ahrefs_domain_rating=30,
        )
        crawled = Website(
            website_url=crawl.website_url,
            domain="crawled.example",
            crawl_id=crawl.id,
            status="qualified",
            category="saas_corporate_marketing",
            page_type="normal",
            discovery_source="tavily",
            discovery_provider="tavily",
            ahrefs_domain_rating=70,
        )
        db.add_all([uncrawled, crawled])
        db.flush()
        discovery_keyword = SearchKeyword(
            keyword="SaaS marketing",
            searched_at=now,
        )
        repeated_discovery_keyword = SearchKeyword(
            keyword=" saas   marketing ",
            searched_at=now - timedelta(days=1),
        )
        crawled.search_keywords.extend(
            [discovery_keyword, repeated_discovery_keyword],
        )
        uncrawled.search_keywords.append(discovery_keyword)
        db.add_all(
            [
                MasterCorpusAnalysis(
                    master_website_id=crawled.master_website_id,
                    algorithm_version=2,
                    source_crawled_at=crawl.crawled_at,
                    computed_at=now,
                ),
                MasterCorpusWord(
                    master_website_id=crawled.master_website_id,
                    word="SaaS",
                    score=1.0,
                    is_phrase=False,
                ),
                MasterCorpusWord(
                    master_website_id=crawled.master_website_id,
                    word="strategy",
                    score=1.0,
                    is_phrase=False,
                ),
                MasterCorpusWord(
                    master_website_id=crawled.master_website_id,
                    word="business intelligence",
                    score=2.0,
                    is_phrase=True,
                ),
                MasterPageSpeedScan(
                    id=uuid4(),
                    master_website_id=crawled.master_website_id,
                    website_url=crawled.website_url,
                    strategy="desktop",
                    performance=40,
                    accessibility=60,
                    best_practices=70,
                    seo=80,
                    scanned_at=now - timedelta(days=1),
                ),
                MasterPageSpeedScan(
                    id=uuid4(),
                    master_website_id=crawled.master_website_id,
                    website_url=crawled.website_url,
                    strategy="desktop",
                    performance=92,
                    accessibility=88,
                    best_practices=94,
                    seo=100,
                    scanned_at=now,
                ),
                MasterPageSpeedScan(
                    id=uuid4(),
                    master_website_id=crawled.master_website_id,
                    website_url=crawled.website_url,
                    strategy="mobile",
                    performance=48,
                    accessibility=90,
                    best_practices=80,
                    seo=100,
                    scanned_at=now,
                ),
                MasterHypeStatProfile(
                    master_website_id=crawled.master_website_id,
                    status="succeeded",
                    raw_payload={"data": {}},
                ),
            ]
        )
        db.commit()
        crawled_master_id = crawled.master_website_id
        uncrawled_master_id = uncrawled.master_website_id
    with TestingMasterSessionLocal() as master_db:
        master_db.get(MasterWebsite, crawled_master_id).ahrefs_domain_rating = 70
        master_db.get(MasterWebsite, uncrawled_master_id).ahrefs_domain_rating = 30
        master_db.commit()

    pending = client.get("/api/v1/websites/analytics")
    assert pending.status_code == 202
    assert pending.headers["retry-after"] == "3"
    assert pending.json() == {
        "status": "pending",
        "retry_after_seconds": 3,
    }
    assert process_next_website_analytics_refresh(TestingSessionLocal)

    response = client.get("/api/v1/websites/analytics")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ready"
    assert data["total_websites"] == 2
    assert data["crawled_websites"] == 1
    assert data["crawled_percentage"] == 50.0
    assert data["coverage"] == {
        "domain_rating": 2,
        "hypestat": 1,
        "pagespeed_any": 1,
        "pagespeed_desktop": 1,
        "pagespeed_mobile": 1,
    }
    assert {item["key"]: item["count"] for item in data["status_breakdown"]} == {
        "qualified": 1,
        "new": 1,
    }
    assert data["domain_rating"]["average"] == 50.0
    assert data["domain_rating"]["median"] == 50.0
    assert data["pagespeed_desktop"]["averages"]["performance"] == 92.0
    assert data["pagespeed_desktop"]["performance_distribution"] == [
        {"key": "poor", "count": 0, "percentage": 0.0},
        {"key": "needs_improvement", "count": 0, "percentage": 0.0},
        {"key": "good", "count": 1, "percentage": 100.0},
    ]
    assert data["pagespeed_mobile"]["averages"]["performance"] == 48.0
    assert data["content_keywords"] == {
        "analyzed_websites": 1,
        "crawled_websites": 1,
        "unique_words": 2,
        "unique_phrases": 1,
        "top_words": [
            {
                "keyword": "saas",
                "website_count": 1,
                "website_percentage": 100.0,
            },
            {
                "keyword": "strategy",
                "website_count": 1,
                "website_percentage": 100.0,
            },
        ],
        "top_phrases": [
            {
                "keyword": "business intelligence",
                "website_count": 1,
                "website_percentage": 100.0,
            },
        ],
    }
    assert data["discovery_keywords"] == {
        "unique_queries": 1,
        "linked_websites": 2,
        "top_queries": [
            {
                "keyword": "saas marketing",
                "website_count": 2,
                "website_percentage": 100.0,
                "search_count": 2,
            },
        ],
    }


def test_website_analytics_excludes_corpus_terms_from_older_crawl(client):
    now = datetime.now(timezone.utc)
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(
            website_url="https://stale.example/",
            crawled_at=now,
        )
        db.add(crawl)
        db.flush()
        website = Website(
            website_url=crawl.website_url,
            domain="stale.example",
            crawl_id=crawl.id,
            status="qualified",
            category="saas_corporate_marketing",
            page_type="normal",
            discovery_source="tavily",
        )
        db.add(website)
        db.flush()
        db.add_all(
            [
                MasterCorpusAnalysis(
                    master_website_id=website.master_website_id,
                    algorithm_version=2,
                    source_crawled_at=now - timedelta(days=1),
                    computed_at=now,
                ),
                MasterCorpusWord(
                    master_website_id=website.master_website_id,
                    word="stale",
                    score=1.0,
                    is_phrase=False,
                ),
            ],
        )
        db.commit()

    pending = client.get("/api/v1/websites/analytics")
    assert pending.status_code == 202
    assert process_next_website_analytics_refresh(TestingSessionLocal)

    response = client.get("/api/v1/websites/analytics")
    assert response.status_code == 200
    content_keywords = response.json()["content_keywords"]
    assert content_keywords["analyzed_websites"] == 0
    assert content_keywords["crawled_websites"] == 1
    assert content_keywords["unique_words"] == 0
    assert content_keywords["top_words"] == []


def test_stale_website_analytics_snapshot_is_served_while_refreshing(client):
    pending = client.get("/api/v1/websites/analytics")
    assert pending.status_code == 202
    assert process_next_website_analytics_refresh(TestingSessionLocal)

    stale_generated_at = datetime.now(timezone.utc) - timedelta(minutes=6)
    with TestingSessionLocal() as db:
        snapshot = db.query(WebsiteAnalyticsSnapshot).one()
        snapshot.generated_at = stale_generated_at
        snapshot.refresh_requested_at = stale_generated_at
        snapshot.payload = {
            **snapshot.payload,
            "generated_at": stale_generated_at.isoformat(),
        }
        db.commit()

    stale_response = client.get("/api/v1/websites/analytics")
    assert stale_response.status_code == 200
    assert datetime.fromisoformat(
        stale_response.json()["generated_at"].replace("Z", "+00:00"),
    ) == stale_generated_at
    assert process_next_website_analytics_refresh(TestingSessionLocal)

    refreshed_response = client.get("/api/v1/websites/analytics")
    assert refreshed_response.status_code == 200
    assert (
        datetime.fromisoformat(refreshed_response.json()["generated_at"])
        > stale_generated_at
    )
