
import sys
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.database import SessionLocal
from app.api.deps import get_db
from app.main import app
from app import models  # Ensure models are registered
from app.config import settings
from app.services import crawl_storage
from app.tenant_context import TenantContext


CRAWLER_WORKER_PATH = Path(__file__).resolve().parents[2] / "website-crawler-worker"
sys.path.insert(0, str(CRAWLER_WORKER_PATH))


TEST_DATABASE_URL = "sqlite://"

test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestingSessionLocal = sessionmaker(
    bind=test_engine,
    autoflush=False,
    expire_on_commit=False,
)


def store_test_crawl_document(db, crawl, **document):
    crawl_storage.stage_crawl_document(
        db,
        crawl,
        {
            "schema_version": crawl_storage.CRAWL_DOCUMENT_SCHEMA_VERSION,
            "website_url": crawl.website_url,
            **document,
        },
    )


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
    monkeypatch.setattr("app.main.should_auto_migrate", lambda: False)
    monkeypatch.setattr(settings, "access_token_secret", "11" * 32)
    monkeypatch.setattr(settings, "refresh_token_secret", "22" * 32)
    monkeypatch.setattr(settings, "environment", "test")
    monkeypatch.setattr(settings, "tavily_api_key", None)
    monkeypatch.setattr(settings, "octoparse_api_key", None)
    monkeypatch.setattr(settings, "google_pagespeed_api_key", None)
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
    Base.metadata.drop_all(bind=test_engine)
