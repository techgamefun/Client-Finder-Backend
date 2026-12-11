
import sys
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import UUID
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.database import SessionLocal
from app.master_models import MasterBase
from app.master_models import MasterWebsite, MasterWebsiteCrawl
from app.api.deps import get_db
from app.main import app
from app import models  # Ensure models are registered
from app.config import settings
from app.services.websites import master_websites, website_analytics_index
from app.services.crawl import crawl_storage
from app.services.normalization import normalize_domain
from app.tenant_context import TenantContext


CRAWLER_WORKER_PATH = Path(__file__).resolve().parents[2] / "website-crawler-worker"
sys.path.insert(0, str(CRAWLER_WORKER_PATH))


TEST_DATABASE_URL = "sqlite://"

test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
master_test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestingSessionLocal = sessionmaker(
    bind=test_engine,
    autoflush=False,
    expire_on_commit=False,
)
TestingMasterSessionLocal = sessionmaker(
    bind=master_test_engine,
    autoflush=False,
    expire_on_commit=False,
)


def WebsiteCrawl(
    *,
    website_url: str,
    source: str = "crawler",
    crawled_at: datetime | None = None,
    **_legacy_fields,
):
    domain = normalize_domain(website_url)
    if domain is None:
        raise ValueError(f"Unable to normalize website URL: {website_url}")
    with TestingMasterSessionLocal() as master_db:
        master_website = master_db.scalar(
            select(MasterWebsite).where(MasterWebsite.domain == domain)
        )
        if master_website is None:
            master_website = MasterWebsite(
                id=uuid4(),
                domain=domain,
                website_url=website_url,
            )
            master_db.add(master_website)
            master_db.commit()
    return MasterWebsiteCrawl(
        id=uuid4(),
        master_website_id=master_website.id,
        website_url=website_url,
        source=source,
        crawled_at=crawled_at or datetime.now(timezone.utc),
    )


@event.listens_for(TestingSessionLocal.class_, "before_flush")
def _link_test_websites_and_crawls(session, _flush_context, _instances):
    new_items = list(session.new)
    with TestingMasterSessionLocal() as master_db:
        for website in new_items:
            if not isinstance(website, models.Website) or website.master_website_id:
                continue
            domain = normalize_domain(website.domain or website.website_url)
            if domain is None:
                raise ValueError(
                    f"Unable to normalize website URL: {website.website_url}"
                )
            master_website = master_db.scalar(
                select(MasterWebsite).where(MasterWebsite.domain == domain)
            )
            if master_website is None:
                master_website = MasterWebsite(
                    id=uuid4(),
                    domain=domain,
                    website_url=website.website_url,
                )
                master_db.add(master_website)
                master_db.flush()
            website.master_website_id = master_website.id
            for field in (
                "category",
                "page_type",
                "language",
                "favicon_url",
                "ahrefs_domain_rating",
                "ahrefs_domain_rating_license_url",
                "ahrefs_domain_rating_fetched_at",
            ):
                value = getattr(website, field, None)
                if value is not None:
                    setattr(master_website, field, value)
            if website.site_topic:
                master_website.site_topic = website.site_topic
        master_db.commit()

    master_db = TestingMasterSessionLocal()
    try:
        for item in new_items:
            if not isinstance(item, MasterBase):
                continue
            if isinstance(item, MasterWebsite) and item.id is None:
                item.id = uuid4()
                item.site_topic = item.site_topic or []
            values = {
                attribute.key: getattr(item, attribute.key)
                for attribute in inspect(item).mapper.column_attrs
            }
            master_db.merge(type(item)(**values))
        master_db.commit()
    except Exception:
        master_db.rollback()
        raise
    finally:
        master_db.close()


def store_test_crawl_document(db, crawl, **document):
    with TestingMasterSessionLocal() as master_db:
        master_crawl = master_db.get(MasterWebsiteCrawl, crawl.id)
        if master_crawl is None:
            master_crawl = MasterWebsiteCrawl(
                id=crawl.id,
                master_website_id=crawl.master_website_id,
                website_url=crawl.website_url,
                source=crawl.source,
                crawled_at=crawl.crawled_at,
            )
            master_db.add(master_crawl)
            master_db.flush()
        crawl_storage.stage_crawl_document(
            master_db,
            master_crawl,
            {
                "schema_version": crawl_storage.CRAWL_DOCUMENT_SCHEMA_VERSION,
                "website_url": crawl.website_url,
                **document,
            },
        )
        master_db.commit()


def create_invited_member(
    admin_client: TestClient,
    *,
    email: str,
    password: str,
    role: str = "user",
) -> dict:
    invitation = admin_client.post(
        "/api/v1/auth/invitations",
        json={"email": email, "role": role},
    )
    assert invitation.status_code == 201
    token = parse_qs(urlparse(invitation.json()["invitation_url"]).query)["token"][0]
    with TestClient(app) as invitee:
        accepted = invitee.post(
            f"/api/v1/auth/invitations/{token}/accept",
            json={
                "first_name": "Test",
                "last_name": "Member",
                "password": password,
            },
        )
    assert accepted.status_code == 200
    return accepted.json()


@pytest.fixture
def client(monkeypatch):
    Base.metadata.create_all(bind=test_engine)
    MasterBase.metadata.create_all(bind=test_engine)
    MasterBase.metadata.create_all(bind=master_test_engine)
    monkeypatch.setattr(
        master_websites,
        "get_master_session",
        lambda: TestingMasterSessionLocal(),
    )
    monkeypatch.setattr(
        website_analytics_index,
        "SessionLocal",
        TestingSessionLocal,
    )
    monkeypatch.setattr(
        website_analytics_index,
        "get_master_session",
        lambda: TestingMasterSessionLocal(),
    )
    monkeypatch.setattr("app.main.should_auto_migrate", lambda: False)
    monkeypatch.setattr(settings, "access_token_secret", "11" * 32)
    monkeypatch.setattr(settings, "refresh_token_secret", "22" * 32)
    monkeypatch.setattr(settings, "environment", "test")
    monkeypatch.setattr(settings, "job_retention_enabled", False)
    monkeypatch.setattr(settings, "tavily_api_key", None)
    monkeypatch.setattr(settings, "octoparse_api_key", None)
    monkeypatch.setattr(settings, "google_pagespeed_api_key", None)
    monkeypatch.setattr(
        settings,
        "provider_key_encryption_key",
        "fXV5sWjsKB6JgeU_G8q1Zex6MNUhTHm09B9p5l-Y30w=",
    )
    monkeypatch.setattr(settings, "b2_s3_endpoint", "https://s3.example.test")
    monkeypatch.setattr(settings, "b2_key_id", "test-b2-key")
    monkeypatch.setattr(settings, "b2_app_key", "test-b2-secret")
    monkeypatch.setattr(settings, "b2_region", "us-west-004")
    monkeypatch.setattr(settings, "b2_bucket_name", "test-crawl-bucket")

    objects: dict[tuple[str, str], tuple[bytes, str | None]] = {}

    class FakeS3Client:
        def put_object(self, **kwargs):
            objects[(kwargs["Bucket"], kwargs["Key"])] = (
                kwargs["Body"],
                kwargs.get("ContentEncoding"),
            )

        def get_object(self, **kwargs):
            payload, encoding = objects[(kwargs["Bucket"], kwargs["Key"])]
            return {
                "Body": BytesIO(payload),
                "ContentEncoding": encoding,
            }

        def delete_object(self, **kwargs):
            objects.pop((kwargs["Bucket"], kwargs["Key"]), None)

    fake_s3_client = FakeS3Client()
    monkeypatch.setattr(
        crawl_storage.boto3,
        "client",
        lambda *_args, **_kwargs: fake_s3_client,
    )
    crawl_storage._get_s3_client.cache_clear()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.state.session_factory = TestingSessionLocal

    with TestClient(app) as test_client:
        bootstrap_response = test_client.post(
            "/api/v1/auth/bootstrap",
            json={
                "email": "admin@example.test",
                "password": "test-password-long-enough",
                "first_name": "Test",
                "last_name": "Admin",
            },
        )
        assert bootstrap_response.status_code == 200
        bootstrap_session = bootstrap_response.json()
        assert bootstrap_session["organizations"][0]["is_personal"] is True
        organization_response = test_client.post(
            "/api/v1/auth/organizations",
            json={"name": "Test Organization"},
        )
        assert organization_response.status_code == 201
        session = organization_response.json()
        TestingSessionLocal.configure(
            info={
                "tenant_context": TenantContext(
                    organization_id=UUID(session["organization_id"]),
                    user_id=UUID(session["user"]["id"]),
                    email=session["user"]["email"],
                    role=session["user"]["role"],
                )
            }
        )
        yield test_client

    app.dependency_overrides.clear()
    crawl_storage._get_s3_client.cache_clear()
    app.state.session_factory = SessionLocal
    TestingSessionLocal.configure(info={})
    MasterBase.metadata.drop_all(bind=master_test_engine)
    MasterBase.metadata.drop_all(bind=test_engine)
    Base.metadata.drop_all(bind=test_engine)
