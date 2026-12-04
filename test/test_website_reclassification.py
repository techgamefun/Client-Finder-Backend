from uuid import UUID

from sqlalchemy import select

from conftest import TestingSessionLocal, store_test_crawl_document
from app.models import Website, WebsiteClassificationJob, WebsiteCrawl
from app.services.crawl_storage import CRAWL_DOCUMENT_SCHEMA_VERSION, stage_crawl_document


def test_reclassify_website_queues_job_for_saved_homepage(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(website_url="https://saved.example/")
        db.add(crawl)
        db.flush()
        stage_crawl_document(
            db,
            crawl,
            {
                "schema_version": CRAWL_DOCUMENT_SCHEMA_VERSION,
                "website_url": crawl.website_url,
                "home_page_url": crawl.website_url,
                "home_content": "Property management software for rental homes.",
                "pages": [
                    {
                        "url": "https://saved.example/about",
                        "classification_signals": {"page_title": "About us"},
                    },
                    {
                        "url": "https://saved.example/",
                        "classification_signals": {
                            "page_title": "Saved homepage",
                            "heading_texts": ["Homepage heading"],
                        },
                    },
                ],
            },
        )
        website = Website(
            website_url=crawl.website_url,
            domain="saved.example",
            crawl_id=crawl.id,
            page_type="other",
            site_topic=["old topic"],
        )
        db.add(website)
        db.commit()
        website_id = website.id
        crawl_id = crawl.id

    response = client.post(f"/api/v1/websites/{website_id}/reclassify")

    assert response.status_code == 202
    result = response.json()
    assert result["website_id"] == str(website_id)
    assert result["domain"] == "saved.example"
    assert result["status"] == "queued"
    assert result["attempts"] == 0

    repeated = client.post(f"/api/v1/websites/{website_id}/reclassify")
    assert repeated.status_code == 202
    assert repeated.json()["id"] == result["id"]

    with TestingSessionLocal() as db:
        job = db.get(WebsiteClassificationJob, UUID(result["id"]))
        website = db.get(Website, website_id)
    assert job is not None
    assert job.source_crawl_id == crawl_id
    assert job.status == "queued"
    assert website is not None
    assert website.page_type == "other"
    assert website.site_topic == ["old topic"]


def test_reclassify_website_requires_saved_crawl(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://uncrawled.example/",
            domain="uncrawled.example",
            discovery_source="manual",
        )
        db.add(website)
        db.commit()
        website_id = website.id

    response = client.post(f"/api/v1/websites/{website_id}/reclassify")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "This website has no saved crawl data to classify."
    )


def test_reclassify_website_requires_saved_crawl_document(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(website_url="https://missing-document.example/")
        db.add(crawl)
        db.flush()
        website = Website(
            website_url=crawl.website_url,
            domain="missing-document.example",
            crawl_id=crawl.id,
        )
        db.add(website)
        db.commit()
        website_id = website.id

    response = client.post(f"/api/v1/websites/{website_id}/reclassify")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "This website has no saved crawl document to classify."
    )


def test_reclassify_website_queues_when_homepage_signals_are_missing(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(website_url="https://empty.example/")
        db.add(crawl)
        db.flush()
        store_test_crawl_document(db, crawl)
        website = Website(
            website_url=crawl.website_url,
            domain="empty.example",
            crawl_id=crawl.id,
        )
        db.add(website)
        db.commit()
        website_id = website.id

    response = client.post(f"/api/v1/websites/{website_id}/reclassify")

    assert response.status_code == 202
    assert response.json()["status"] == "queued"


def test_bulk_reclassification_queues_eligible_websites_and_is_idempotent(client):
    with TestingSessionLocal() as db:
        missing_type_crawl = WebsiteCrawl(
            website_url="https://missing-type.example/",
        )
        missing_topic_crawl = WebsiteCrawl(
            website_url="https://missing-topic.example/",
        )
        complete_crawl = WebsiteCrawl(website_url="https://complete.example/")
        missing_signals_crawl = WebsiteCrawl(
            website_url="https://missing-signals.example/",
        )
        db.add_all(
            [
                missing_type_crawl,
                missing_topic_crawl,
                complete_crawl,
                missing_signals_crawl,
            ]
        )
        db.flush()
        for crawl, title in (
            (missing_type_crawl, "Missing type"),
            (missing_topic_crawl, "Missing topic"),
            (complete_crawl, "Complete"),
        ):
            store_test_crawl_document(
                db,
                crawl,
                home_page_url=crawl.website_url,
                pages=[
                    {
                        "url": crawl.website_url,
                        "classification_signals": {"page_title": title},
                    },
                ],
            )
        store_test_crawl_document(db, missing_signals_crawl)
        websites = [
            Website(
                website_url=missing_type_crawl.website_url,
                domain="missing-type.example",
                crawl_id=missing_type_crawl.id,
                page_type=None,
                site_topic=["existing topic"],
            ),
            Website(
                website_url=missing_topic_crawl.website_url,
                domain="missing-topic.example",
                crawl_id=missing_topic_crawl.id,
                page_type="business_site",
                site_topic=[],
            ),
            Website(
                website_url=complete_crawl.website_url,
                domain="complete.example",
                crawl_id=complete_crawl.id,
                page_type="news",
                site_topic=["existing topic"],
            ),
            Website(
                website_url=missing_signals_crawl.website_url,
                domain="missing-signals.example",
                crawl_id=missing_signals_crawl.id,
                page_type=None,
                site_topic=[],
            ),
        ]
        db.add_all(websites)
        db.commit()

    response = client.post("/api/v1/websites/reclassify-unclassified")

    assert response.status_code == 202
    assert response.json() == {
        "eligible_count": 3,
        "queued_count": 3,
        "already_queued_count": 0,
        "skipped_count": 0,
    }

    repeated = client.post("/api/v1/websites/reclassify-unclassified")
    assert repeated.status_code == 202
    assert repeated.json() == {
        "eligible_count": 3,
        "queued_count": 0,
        "already_queued_count": 3,
        "skipped_count": 0,
    }

    with TestingSessionLocal() as db:
        jobs = db.scalars(select(WebsiteClassificationJob)).all()
    assert len(jobs) == 3
    assert all(job.status == "queued" for job in jobs)


def test_classification_jobs_can_be_polled(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(website_url="https://queued.example/")
        db.add(crawl)
        db.flush()
        store_test_crawl_document(
            db,
            crawl,
            home_page_url=crawl.website_url,
            pages=[
                {
                    "url": crawl.website_url,
                    "classification_signals": {"page_title": "Queued"},
                },
            ],
        )
        website = Website(
            website_url=crawl.website_url,
            domain="queued.example",
            crawl_id=crawl.id,
        )
        db.add(website)
        db.commit()
        website_id = website.id

    queued = client.post(f"/api/v1/websites/{website_id}/reclassify").json()

    status_response = client.get(
        f"/api/v1/websites/classification-jobs/{queued['id']}",
    )
    assert status_response.status_code == 200
    assert status_response.json()["status"] == "queued"

    list_response = client.get("/api/v1/websites/classification-jobs")
    assert list_response.status_code == 200
    assert list_response.json()["total_count"] == 1
    assert list_response.json()["status_counts"] == {"queued": 1}

    with TestingSessionLocal() as db:
        job = db.scalar(
            select(WebsiteClassificationJob).where(
                WebsiteClassificationJob.id == UUID(queued["id"]),
            )
        )
        assert job is not None
        job.status = "failed"
        job.error = "Temporary storage failure."
        db.commit()

    retry_response = client.post(
        f"/api/v1/websites/classification-jobs/{queued['id']}/retry",
    )
    assert retry_response.status_code == 202
    assert retry_response.json()["status"] == "queued"
    assert retry_response.json()["error"] is None
