import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest
from sqlalchemy import func, select

from conftest import TestingSessionLocal
from app.models import (
    Website,
    WebsiteCrawl,
    WebsiteCrawlJob,
    WebsiteGroup,
)
from app.services import redis_queue
from app.services.redis_queue import RedisQueueError


def test_upstash_queue_uses_rest_commands(monkeypatch):
    received_commands: list[list[str]] = []

    class MockAsyncClient:
        def __init__(self, **_kwargs) -> None:
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url, *, headers, json):
            assert url == "https://redis.example"
            assert headers == {"Authorization": "Bearer test-token"}
            received_commands.append(json)
            return httpx.Response(
                200,
                json={"result": 1},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(
        redis_queue.settings,
        "upstash_redis_rest_url",
        "https://redis.example/",
    )
    monkeypatch.setattr(
        redis_queue.settings,
        "upstash_redis_rest_token",
        "test-token",
    )
    monkeypatch.setattr(redis_queue.httpx, "AsyncClient", MockAsyncClient)

    async def exercise_queue():
        await redis_queue.enqueue_job("job-123")

    asyncio.run(exercise_queue())
    assert received_commands == [["LPUSH", "website-crawl:jobs", "job-123"]]


def test_upstash_queue_error_includes_provider_reason(monkeypatch):
    class MockAsyncClient:
        def __init__(self, **_kwargs) -> None:
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def post(self, url, *, headers, json):
            return httpx.Response(
                200,
                json={"error": "WRONGPASS invalid username-password pair"},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(
        redis_queue.settings,
        "upstash_redis_rest_url",
        "https://redis.example/",
    )
    monkeypatch.setattr(
        redis_queue.settings,
        "upstash_redis_rest_token",
        "test-token",
    )
    monkeypatch.setattr(redis_queue.httpx, "AsyncClient", MockAsyncClient)

    with pytest.raises(RedisQueueError, match="WRONGPASS"):
        asyncio.run(redis_queue.enqueue_job("job-123"))


def test_crawl_endpoint_queues_job_and_exposes_status(client, monkeypatch):
    enqueued_ids: list[str] = []

    async def fake_enqueue(job_id: str) -> None:
        enqueued_ids.append(job_id)

    monkeypatch.setattr(
        "app.services.crawl_jobs.enqueue_job",
        fake_enqueue,
    )

    response = client.post(
        "/api/v1/crawler/crawl",
        json={"website_url": "https://example.com"},
    )

    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "queued"
    assert job["website_url"] == "https://example.com/"
    assert job["started_at"] is None
    assert job["result"] is None
    assert enqueued_ids == [job["id"]]

    status_response = client.get(f"/api/v1/crawler/jobs/{job['id']}")
    assert status_response.status_code == 200
    assert status_response.json()["status"] == "queued"

    queue_response = client.get("/api/v1/crawler/jobs")
    assert queue_response.status_code == 200
    assert [queued_job["id"] for queued_job in queue_response.json()["items"]] == [
        job["id"]
    ]

    with TestingSessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(WebsiteCrawl)) == 0
        assert db.get(WebsiteCrawlJob, UUID(job["id"])) is not None


def test_single_crawl_can_create_and_assign_a_website_group(client, monkeypatch):
    async def fake_enqueue(_job_id: str) -> None:
        return None

    monkeypatch.setattr("app.services.crawl_jobs.enqueue_job", fake_enqueue)
    response = client.post(
        "/api/v1/crawler/crawl",
        json={
            "website_url": "https://grouped.example/",
            "new_group_name": "New prospects",
        },
    )

    assert response.status_code == 202, response.text
    with TestingSessionLocal() as db:
        group = db.scalar(
            select(WebsiteGroup).where(WebsiteGroup.name == "New prospects")
        )
        website = db.scalar(
            select(Website).where(Website.domain == "grouped.example")
        )
        assert group is not None
        assert website is not None
        assert website in group.websites


def test_batch_crawl_can_add_websites_to_an_existing_group(client, monkeypatch):
    async def fake_enqueue(_job_ids: list[str]) -> None:
        return None

    monkeypatch.setattr(
        "app.services.crawl_jobs.enqueue_crawl_jobs",
        fake_enqueue,
    )
    with TestingSessionLocal() as db:
        group = WebsiteGroup(name="Existing prospects")
        db.add(group)
        db.commit()
        group_id = group.id

    response = client.post(
        "/api/v1/crawler/crawl/batch",
        json={
            "website_urls": [
                "https://first-grouped.example/",
                "https://second-grouped.example/",
            ],
            "group_id": str(group_id),
        },
    )

    assert response.status_code == 202, response.text
    with TestingSessionLocal() as db:
        group = db.scalar(
            select(WebsiteGroup).where(WebsiteGroup.id == group_id)
        )
        assert group is not None
        assert {website.domain for website in group.websites} == {
            "first-grouped.example",
            "second-grouped.example",
        }


def test_crawl_endpoint_reports_redis_queue_failure(client, monkeypatch):
    async def fail_enqueue(_job_id: str) -> None:
        raise RedisQueueError("queue unavailable")

    monkeypatch.setattr(
        "app.services.crawl_jobs.enqueue_job",
        fail_enqueue,
    )

    response = client.post(
        "/api/v1/crawler/crawl",
        json={"website_url": "https://example.com"},
    )

    assert response.status_code == 202
    job_id = UUID(response.json()["id"])
    assert response.json()["status"] == "queued"
    assert response.json()["error"] is None
    assert response.json()["completed_at"] is None
    with TestingSessionLocal() as db:
        job = db.get(WebsiteCrawlJob, job_id)
        assert job is not None
        assert job.status == "queued"


def test_failed_crawl_job_can_be_retried(client, monkeypatch):
    enqueued_ids: list[str] = []

    async def fake_enqueue(job_id: str) -> None:
        enqueued_ids.append(job_id)

    monkeypatch.setattr(
        "app.services.crawl_jobs.enqueue_job",
        fake_enqueue,
    )
    with TestingSessionLocal() as db:
        job = WebsiteCrawlJob(
            website_url="https://example.com/",
            status="failed",
            attempts=3,
            error="The crawler service failed.",
            started_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            completed_at=datetime.now(timezone.utc),
        )
        db.add(job)
        db.commit()
        job_id = job.id

    response = client.post(f"/api/v1/crawler/jobs/{job_id}/retry")

    assert response.status_code == 202
    retried = response.json()
    assert retried["status"] == "queued"
    assert retried["attempts"] == 0
    assert retried["error"] is None
    assert retried["started_at"] is None
    assert retried["completed_at"] is None
    assert enqueued_ids == [str(job_id)]


def test_non_failed_crawl_job_cannot_be_retried(client):
    with TestingSessionLocal() as db:
        job = WebsiteCrawlJob(
            website_url="https://example.com/",
            status="queued",
        )
        db.add(job)
        db.commit()
        job_id = job.id

    response = client.post(f"/api/v1/crawler/jobs/{job_id}/retry")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Only failed website crawl jobs can be retried."
    )
