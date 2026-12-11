from datetime import datetime, timezone

from sqlalchemy import select

from app.models import (
    Website,
    WebsiteAnalyticsIndex,
    WebsiteCorpusAnalysisJob,
)
from app.master_models import MasterCorpusAnalysis, MasterCorpusWord
from app.services.websites.master_websites import get_or_create_master_website
from app.services.websites.website_analytics_index import (
    sync_website_analytics_indexes,
)
from conftest import (
    TestingSessionLocal,
    WebsiteCrawl,
    store_test_crawl_document,
)


def _create_crawled_website(
    db,
    domain: str,
    *,
    crawled_at: datetime,
) -> Website:
    website_url = f"https://{domain}/"
    crawl = WebsiteCrawl(
        website_url=website_url,
        crawled_at=crawled_at,
    )
    db.add(crawl)
    db.flush()
    store_test_crawl_document(
        db,
        crawl,
        pages=[
            {
                "url": website_url,
                "classification_signals": {
                    "page_title": f"{domain} services",
                    "meta_description": f"Services from {domain}",
                },
            },
        ],
    )
    website = Website(
        website_url=website_url,
        domain=domain,
        crawl_id=crawl.id,
        discovery_source="manual",
    )
    db.add(website)
    db.flush()
    return website


def _disable_keyword_dispatch(monkeypatch):
    async def no_dispatch(_job_ids):
        return None

    monkeypatch.setattr(
        "app.api.websites.enqueue_website_corpus_analysis_jobs",
        no_dispatch,
    )


def test_corpus_words_returns_empty_without_crawled_websites(client):
    response = client.get("/api/v1/websites/corpus-words")

    assert response.status_code == 200
    assert response.json() == {
        "websites": [],
        "pending_website_ids": [],
        "failed_website_ids": [],
    }


def test_corpus_words_endpoint_queues_stale_sites_without_analyzing(
    client,
    monkeypatch,
):
    _disable_keyword_dispatch(monkeypatch)
    crawled_at = datetime(2026, 11, 14, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        visible = _create_crawled_website(
            db,
            "visible.example",
            crawled_at=crawled_at,
        )
        _create_crawled_website(
            db,
            "off-page.example",
            crawled_at=crawled_at,
        )
        visible_id = visible.id
        db.commit()

    response = client.get(
        "/api/v1/websites/corpus-words",
        params={"website_ids": str(visible_id)},
    )

    assert response.status_code == 200
    assert response.json()["websites"] == []
    assert response.json()["pending_website_ids"] == [str(visible_id)]
    with TestingSessionLocal() as db:
        jobs = db.scalars(select(WebsiteCorpusAnalysisJob)).all()
        assert len(jobs) == 1
        assert jobs[0].website_id == visible_id

    queue_response = client.get("/api/v1/websites/corpus-words/jobs")
    assert queue_response.status_code == 200
    queue_result = queue_response.json()
    assert len(queue_result["items"]) == 1
    assert queue_result["items"][0]["website_id"] == str(visible_id)
    assert queue_result["items"][0]["status"] == "queued"
    assert queue_result["total_count"] == 1
    assert queue_result["status_counts"] == {"queued": 1}

    registry_response = client.get("/api/v1/websites/registry-page")
    assert registry_response.status_code == 200
    registry_item = next(
        item
        for item in registry_response.json()["items"]
        if item["id"] == str(visible_id)
    )
    assert registry_item["corpus_status"] == "pending"
    assert registry_item["corpus_words"] == []


def test_corpus_analysis_jobs_search_status_and_pagination(client):
    crawled_at = datetime(2026, 11, 14, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        jobs = []
        for domain, status in (
            ("alpha-one.example", "queued"),
            ("alpha-two.example", "queued"),
            ("alpha-three.example", "failed"),
            ("beta.example", "queued"),
        ):
            website = _create_crawled_website(
                db,
                domain,
                crawled_at=crawled_at,
            )
            job = WebsiteCorpusAnalysisJob(
                website_id=website.id,
                source_crawled_at=crawled_at,
                status=status,
            )
            db.add(job)
            jobs.append(job)
        db.commit()
        expected_job_ids = {str(job.id) for job in jobs[:2]}

    response = client.get(
        "/api/v1/websites/corpus-words/jobs",
        params={
            "search": "alpha",
            "status": "queued",
            "page": 2,
            "page_size": 1,
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert len(result["items"]) == 1
    assert result["items"][0]["id"] in expected_job_ids
    assert result["total_count"] == 2
    assert result["page"] == 2
    assert result["page_size"] == 1
    assert result["status_counts"] == {"queued": 2, "failed": 1}


def test_corpus_words_endpoint_reads_current_shared_master_analysis(client):
    crawled_at = datetime(2026, 11, 14, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        website = _create_crawled_website(
            db,
            "shared-corpus.example",
            crawled_at=crawled_at,
        )
        website.master_website_id = get_or_create_master_website(
            website.domain,
            website.website_url,
            {
                "corpus": {
                    "words": [
                        {
                            "word": "consulting",
                            "score": 1.5,
                            "is_phrase": False,
                        }
                    ],
                    "algorithm_version": 2,
                    "source_crawled_at": crawled_at.isoformat(),
                    "computed_at": crawled_at.isoformat(),
                }
            },
        )
        website_id = website.id
        master_website_id = website.master_website_id
        db.commit()

    sync_website_analytics_indexes([master_website_id])

    response = client.get(
        "/api/v1/websites/corpus-words",
        params={"website_ids": str(website_id)},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["websites"] == [
        {
            "website_id": str(website_id),
            "domain": "shared-corpus.example",
            "words": [
                {
                    "word": "consulting",
                    "score": 1.5,
                    "is_phrase": False,
                }
            ],
            "computed_at": crawled_at.isoformat().replace("+00:00", "Z"),
        }
    ]
    assert result["pending_website_ids"] == []
    with TestingSessionLocal() as db:
        assert db.scalars(select(WebsiteCorpusAnalysisJob)).all() == []

    registry_response = client.get("/api/v1/websites/registry-page")
    assert registry_response.status_code == 200
    registry_item = next(
        item
        for item in registry_response.json()["items"]
        if item["id"] == str(website_id)
    )
    assert registry_item["corpus_status"] == "ready"
    assert registry_item["corpus_words"] == [
        {
            "word": "consulting",
            "score": 1.5,
            "is_phrase": False,
        }
    ]
    assert registry_item["corpus_computed_at"] == (
        crawled_at.isoformat().replace("+00:00", "Z")
    )
    with TestingSessionLocal() as db:
        index = db.get(WebsiteAnalyticsIndex, website_id)
        assert index is not None
        assert index.corpus_words == [
            {
                "word": "consulting",
                "score": 1.5,
                "is_phrase": False,
            }
        ]
        assert index.primary_keyword == "consulting"
        assert index.corpus_algorithm_version == 2
        assert index.corpus_source_crawled_at == crawled_at.replace(
            tzinfo=None
        )
        assert index.corpus_computed_at == crawled_at.replace(tzinfo=None)


def test_corpus_words_endpoint_returns_saved_analysis(client):
    crawled_at = datetime(2026, 11, 14, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        website = _create_crawled_website(
            db,
            "example.com",
            crawled_at=crawled_at,
        )
        db.add_all(
            [
                MasterCorpusAnalysis(
                master_website_id=website.master_website_id,
                algorithm_version=2,
                source_crawled_at=crawled_at,
                computed_at=crawled_at,
                ),
                MasterCorpusWord(
                    master_website_id=website.master_website_id,
                    word="home services",
                    score=1.5,
                    is_phrase=True,
                ),
            ],
        )
        db.commit()
        website_id = website.id

    response = client.get(
        "/api/v1/websites/corpus-words",
        params={"website_ids": str(website_id)},
    )
    assert response.status_code == 200
    assert response.json()["websites"][0]["words"][0]["word"] == (
        "home services"
    )
    assert response.json()["pending_website_ids"] == []


def test_failed_keyword_job_is_visible_and_can_be_retried(
    client,
    monkeypatch,
):
    _disable_keyword_dispatch(monkeypatch)
    crawled_at = datetime(2026, 11, 14, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        website = _create_crawled_website(
            db,
            "unavailable.example",
            crawled_at=crawled_at,
        )
        website_id = website.id
        job = WebsiteCorpusAnalysisJob(
            website_id=website_id,
            source_crawled_at=crawled_at,
            status="failed",
            error="analysis failed",
        )
        db.add(job)
        db.commit()
        job_id = job.id

    response = client.get(
        "/api/v1/websites/corpus-words",
        params={"website_ids": str(website_id)},
    )
    assert response.status_code == 200
    assert response.json()["failed_website_ids"] == [str(website_id)]

    retry = client.post(
        f"/api/v1/websites/corpus-words/jobs/{job_id}/retry",
    )
    assert retry.status_code == 202
    assert retry.json()["status"] == "queued"

    with TestingSessionLocal() as db:
        retried_job = db.get(WebsiteCorpusAnalysisJob, job_id)
        assert retried_job is not None
        retried_job.status = "failed"
        db.commit()
    retry_batch = client.post(
        "/api/v1/websites/corpus-words/jobs/retry-batch",
        json={"job_ids": [str(job_id)]},
    )
    assert retry_batch.status_code == 202
    assert retry_batch.json()["retried_job_ids"] == [str(job_id)]
