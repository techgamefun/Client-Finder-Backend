import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID

import httpx
import pytest
from sqlalchemy import create_engine, event, func, inspect, select
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from conftest import TestingSessionLocal, master_test_engine, test_engine
from app.master_models import MasterBase
from app.credential_encryption import encrypt_credential
from app.models import (
    UserProviderCredential,
    Website,
    WebsiteAhrefsDomainRatingJob,
    WebsiteCrawlJob,
    WebsiteCrawlBatchImport,
    WebsiteCrawlBatchImportChunk,
    WebsiteCrawlBatchImportUrl,
    WebsiteGroup,
    WebsiteHypeStatFetchJob,
)
from app.master_models import MasterWebsiteCrawl
from app.request_metrics import begin_request_metrics, reset_request_metrics
from app.services import redis_queue
from app.services.crawl.website_crawl_imports import (
    process_next_website_crawl_import,
)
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

    metrics, token = begin_request_metrics()
    try:
        asyncio.run(exercise_queue())
    finally:
        reset_request_metrics(token)
    assert received_commands == [["LPUSH", "website-crawl:jobs", "job-123"]]
    assert metrics["redis_request_count"] == 1
    assert metrics["redis_duration_ms"] >= 0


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
    hypestat_enqueued_ids: list[str] = []
    ahrefs_enqueued_ids: list[str] = []

    async def fake_enqueue(job_id: str) -> None:
        enqueued_ids.append(job_id)

    async def fake_hypestat_enqueue(job_ids: list[str]) -> None:
        hypestat_enqueued_ids.extend(job_ids)

    async def fake_ahrefs_enqueue(job_ids: list[str]) -> None:
        ahrefs_enqueued_ids.extend(job_ids)

    monkeypatch.setattr(
        "app.services.crawl.crawl_jobs.enqueue_job",
        fake_enqueue,
    )
    monkeypatch.setattr(
        "app.services.websites.website_hypestat_jobs.push_hypestat_fetch_jobs",
        fake_hypestat_enqueue,
    )
    monkeypatch.setattr(
        "app.services.websites.website_ahrefs_jobs.push_ahrefs_domain_rating_jobs",
        fake_ahrefs_enqueue,
    )
    with TestingSessionLocal() as db:
        user_id = db.info["tenant_context"].user_id
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="hypestat",
                api_key_encrypted=encrypt_credential("test-hypestat-key"),
            )
        )
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="ahrefs",
                api_key_encrypted=encrypt_credential("test-ahrefs-key"),
            )
        )
        db.commit()

    response = client.post(
        "/api/v1/websites/add-website",
        json={"website_url": "https://example.com"},
    )

    assert response.status_code == 202
    server_timing = response.headers["server-timing"]
    assert "master-db;dur=" in server_timing
    assert "redis;dur=" in server_timing
    job = response.json()
    assert job["status"] == "queued"
    assert job["website_url"] == "https://example.com/"
    assert job["started_at"] is None
    assert job["result"] is None
    assert enqueued_ids == [job["id"]]
    assert len(hypestat_enqueued_ids) == 1
    assert len(ahrefs_enqueued_ids) == 1

    status_response = client.get(f"/api/v1/crawler/jobs/{job['id']}")
    assert status_response.status_code == 200
    assert status_response.json()["status"] == "queued"

    queue_response = client.get("/api/v1/crawler/jobs")
    assert queue_response.status_code == 200
    assert [queued_job["id"] for queued_job in queue_response.json()["items"]] == [
        job["id"]
    ]

    with TestingSessionLocal() as db:
        assert db.scalar(
            select(func.count()).select_from(MasterWebsiteCrawl)
        ) == 0
        assert db.get(WebsiteCrawlJob, UUID(job["id"])) is not None
        hypestat_job = db.get(
            WebsiteHypeStatFetchJob,
            UUID(hypestat_enqueued_ids[0]),
        )
        assert hypestat_job is not None
        assert hypestat_job.created_by_user_id == user_id
        ahrefs_job = db.get(
            WebsiteAhrefsDomainRatingJob,
            UUID(ahrefs_enqueued_ids[0]),
        )
        assert ahrefs_job is not None
        assert ahrefs_job.created_by_user_id == user_id


def test_single_crawl_can_create_and_assign_a_website_group(client, monkeypatch):
    async def fake_enqueue(_job_id: str) -> None:
        return None

    monkeypatch.setattr("app.services.crawl.crawl_jobs.enqueue_job", fake_enqueue)
    response = client.post(
        "/api/v1/websites/add-website",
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
    hypestat_enqueued_ids: list[str] = []
    ahrefs_enqueued_ids: list[str] = []

    async def fake_enqueue(_job_ids: list[str]) -> None:
        return None

    async def fake_hypestat_enqueue(job_ids: list[str]) -> None:
        hypestat_enqueued_ids.extend(job_ids)

    async def fake_ahrefs_enqueue(job_ids: list[str]) -> None:
        ahrefs_enqueued_ids.extend(job_ids)

    monkeypatch.setattr(
        "app.services.crawl.crawl_jobs.enqueue_crawl_jobs",
        fake_enqueue,
    )
    monkeypatch.setattr(
        "app.services.websites.website_hypestat_jobs.push_hypestat_fetch_jobs",
        fake_hypestat_enqueue,
    )
    monkeypatch.setattr(
        "app.services.websites.website_ahrefs_jobs.push_ahrefs_domain_rating_jobs",
        fake_ahrefs_enqueue,
    )
    with TestingSessionLocal() as db:
        user_id = db.info["tenant_context"].user_id
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="hypestat",
                api_key_encrypted=encrypt_credential("test-hypestat-key"),
            )
        )
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="ahrefs",
                api_key_encrypted=encrypt_credential("test-ahrefs-key"),
            )
        )
        group = WebsiteGroup(name="Existing prospects")
        db.add(group)
        db.commit()
        group_id = group.id

    master_statements = []
    tenant_statements = []

    def record_master_statements(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        master_statements.append(statement)

    def record_tenant_statements(
        _connection,
        _cursor,
        statement,
        _parameters,
        _context,
        _executemany,
    ):
        tenant_statements.append(statement)

    event.listen(
        master_test_engine,
        "before_cursor_execute",
        record_master_statements,
    )
    event.listen(
        test_engine,
        "before_cursor_execute",
        record_tenant_statements,
    )
    try:
        response = client.post(
            "/api/v1/websites/add-websites",
            json={
                "website_urls": [
                    "https://first-grouped.example/",
                    "https://second-grouped.example/",
                ],
                "group_id": str(group_id),
            },
        )
    finally:
        event.remove(
            master_test_engine,
            "before_cursor_execute",
            record_master_statements,
        )
        event.remove(
            test_engine,
            "before_cursor_execute",
            record_tenant_statements,
        )

    assert response.status_code == 202, response.text
    assert sum(
        statement.lstrip().upper().startswith("INSERT INTO MASTER_WEBSITES")
        for statement in master_statements
    ) == 1
    assert sum(
        "FROM EXCLUDED_DOMAINS" in statement.upper()
        for statement in tenant_statements
    ) == 1
    assert len(hypestat_enqueued_ids) == 2
    assert len(ahrefs_enqueued_ids) == 2
    with TestingSessionLocal() as db:
        group = db.scalar(
            select(WebsiteGroup).where(WebsiteGroup.id == group_id)
        )
        assert group is not None
        assert {website.domain for website in group.websites} == {
            "first-grouped.example",
            "second-grouped.example",
        }
        hypestat_jobs = db.scalars(
            select(WebsiteHypeStatFetchJob)
        ).all()
        assert {str(job.id) for job in hypestat_jobs} == set(
            hypestat_enqueued_ids
        )
        ahrefs_jobs = db.scalars(
            select(WebsiteAhrefsDomainRatingJob)
        ).all()
        assert {str(job.id) for job in ahrefs_jobs} == set(
            ahrefs_enqueued_ids
        )


def test_batch_crawl_returns_safe_database_error(client, monkeypatch):
    async def fail_batch(*_args, **_kwargs):
        raise SQLAlchemyError("database credentials must not be exposed")

    monkeypatch.setattr(
        "app.api.website_crawls.create_website_crawl_jobs",
        fail_batch,
    )

    response = client.post(
        "/api/v1/websites/add-websites",
        json={"website_urls": ["https://batch-error.example/"]},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "Database operation failed (SQLAlchemyError). "
        "Check the API server logs for details."
    )
    assert "credentials" not in response.text


def test_website_import_returns_safe_database_error(client, monkeypatch):
    def fail_import(*_args, **_kwargs):
        raise ProgrammingError(
            "INSERT INTO website_crawl_batch_imports",
            {},
            Exception("database credentials must not be exposed"),
        )

    monkeypatch.setattr(
        "app.api.website_crawls.create_website_crawl_import",
        fail_import,
    )

    response = client.post(
        "/api/v1/websites/add-websites/imports",
        json={"website_urls": ["https://import-error.example/"]},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == (
        "Database schema/query error (ProgrammingError). Verify that the "
        "website_crawl_batch_imports table exists in the API's tenant "
        "database and that migrations are current; check API server logs "
        "for the underlying error."
    )
    assert "credentials" not in response.text


def test_large_crawl_import_processes_urls_in_background_chunks(
    client,
    monkeypatch,
    request,
):
    master_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    MasterBase.metadata.create_all(bind=master_engine)

    def cleanup_master_database() -> None:
        MasterBase.metadata.drop_all(bind=master_engine)
        master_engine.dispose()

    request.addfinalizer(cleanup_master_database)
    master_session_factory = sessionmaker(
        bind=master_engine,
        expire_on_commit=False,
    )
    monkeypatch.setattr(
        "app.services.websites.master_websites.get_master_session",
        master_session_factory,
    )
    with TestingSessionLocal() as db:
        user_id = db.info["tenant_context"].user_id
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="hypestat",
                api_key_encrypted=encrypt_credential("test-hypestat-key"),
            )
        )
        db.add(
            UserProviderCredential(
                user_id=user_id,
                provider="ahrefs",
                api_key_encrypted=encrypt_credential("test-ahrefs-key"),
            )
        )
        db.commit()
    enqueued_batches: list[list[str]] = []

    async def fake_enqueue(job_ids: list[str]) -> None:
        enqueued_batches.append(job_ids)

    monkeypatch.setattr(
        "app.services.crawl.website_crawl_imports.enqueue_crawl_jobs",
        fake_enqueue,
    )
    website_urls = [
        f"https://import-{index}.example/"
        for index in range(501)
    ]
    website_urls.append(website_urls[0])

    response = client.post(
        "/api/v1/websites/add-websites/imports",
        json={"website_urls": website_urls},
    )

    assert response.status_code == 202, response.text
    import_data = response.json()
    assert import_data["total_urls"] == 502
    assert import_data["unique_url_count"] == 501
    assert import_data["duplicate_count"] == 1

    with TestingSessionLocal() as db:
        import_job = db.get(WebsiteCrawlBatchImport, UUID(import_data["id"]))
        assert import_job is not None
        assert "website_urls" in inspect(import_job).unloaded
        assert db.scalar(
            select(func.count())
            .select_from(WebsiteCrawlBatchImportUrl)
            .where(WebsiteCrawlBatchImportUrl.import_id == import_job.id)
        ) == 501
        chunks = db.scalars(
            select(WebsiteCrawlBatchImportChunk)
            .where(WebsiteCrawlBatchImportChunk.import_id == import_job.id)
            .order_by(WebsiteCrawlBatchImportChunk.start_url_index)
        ).all()
        assert [
            (chunk.start_url_index, chunk.end_url_index)
            for chunk in chunks
        ] == [(0, 500), (500, 501)]
        chunks[0].status = "processing"
        chunks[0].lease_token = UUID("00000000-0000-0000-0000-000000000001")
        chunks[0].lease_expires_at = datetime.now(timezone.utc) + timedelta(
            minutes=1
        )
        db.commit()

    later_chunk = process_next_website_crawl_import(TestingSessionLocal)
    assert later_chunk is not None
    assert len(later_chunk[1]) == 1
    assert process_next_website_crawl_import(TestingSessionLocal) is None
    with TestingSessionLocal() as db:
        first_chunk = db.scalar(
            select(WebsiteCrawlBatchImportChunk).where(
                WebsiteCrawlBatchImportChunk.import_id
                == UUID(import_data["id"]),
                WebsiteCrawlBatchImportChunk.start_url_index == 0,
            )
        )
        assert first_chunk is not None
        first_chunk.lease_expires_at = datetime.now(timezone.utc) - timedelta(
            seconds=1
        )
        db.commit()
    earlier_chunk = process_next_website_crawl_import(TestingSessionLocal)
    processed_chunks = [later_chunk, earlier_chunk]
    assert all(
        result is not None and result[0] == UUID(import_data["id"])
        for result in processed_chunks
    )
    hypestat_job_ids = [
        job_id
        for result in processed_chunks
        if result is not None
        for job_id in result[2]
    ]
    ahrefs_job_ids = [
        job_id
        for result in processed_chunks
        if result is not None
        for job_id in result[3]
    ]
    enqueued_batches.extend(
        result[1]
        for result in processed_chunks
        if result is not None
    )
    status_response = client.get(
        f"/api/v1/websites/add-websites/imports/{import_data['id']}",
    )
    assert status_response.status_code == 200
    import_data = status_response.json()

    assert import_data["status"] == "completed", import_data
    assert import_data["processed_url_count"] == 501
    assert import_data["queued_count"] == 501
    assert import_data["excluded_count"] == 0
    assert sorted(map(len, enqueued_batches)) == [1, 500]

    with TestingSessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(WebsiteCrawlJob)) == 501
        hypestat_jobs = db.scalars(
            select(WebsiteHypeStatFetchJob)
        ).all()
        assert len(hypestat_jobs) == 501
        assert {job.id for job in hypestat_jobs} == set(hypestat_job_ids)
        ahrefs_jobs = db.scalars(
            select(WebsiteAhrefsDomainRatingJob)
        ).all()
        assert len(ahrefs_jobs) == 501
        assert {job.id for job in ahrefs_jobs} == set(ahrefs_job_ids)


def test_crawl_import_rejects_more_than_one_hundred_thousand_urls(client):
    response = client.post(
        "/api/v1/websites/add-websites/imports",
        json={
            "website_urls": [
                f"https://limit-{index}.example/"
                for index in range(100001)
            ],
        },
    )

    assert response.status_code == 422


def test_crawl_import_accepts_one_hundred_thousand_urls(client):
    response = client.post(
        "/api/v1/websites/add-websites/imports",
        json={
            "website_urls": [
                f"https://maximum-{index}.example/"
                for index in range(100000)
            ],
        },
    )

    assert response.status_code == 202, response.text
    assert response.json()["total_urls"] == 100000
    assert response.json()["unique_url_count"] == 100000


def test_crawl_endpoint_reports_redis_queue_failure(client, monkeypatch):
    async def fail_enqueue(_job_id: str) -> None:
        raise RedisQueueError("queue unavailable")

    monkeypatch.setattr(
        "app.services.crawl.crawl_jobs.enqueue_job",
        fail_enqueue,
    )

    response = client.post(
        "/api/v1/websites/add-website",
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
        "app.services.crawl.crawl_jobs.enqueue_job",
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
