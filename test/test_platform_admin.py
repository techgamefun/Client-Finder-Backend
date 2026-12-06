from urllib.parse import parse_qs, urlparse
from uuid import UUID

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.models import WebsiteCrawlJob
from conftest import TestingSessionLocal


def test_platform_admin_sees_global_totals_and_jobs(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.platform_admin.get_master_session",
        lambda: TestingSessionLocal(),
    )
    session = client.get("/api/v1/auth/me").json()
    other_organization_id = next(
        organization["id"]
        for organization in session["organizations"]
        if organization["id"] != session["organization_id"]
    )
    other_organization_name = next(
        organization["name"]
        for organization in session["organizations"]
        if organization["id"] == other_organization_id
    )
    second_organization = client.post(
        "/api/v1/auth/organizations",
        json={"name": "Second Platform Organization"},
    )
    assert second_organization.status_code == 201
    with TestingSessionLocal() as db:
        db.execute(
            WebsiteCrawlJob.__table__.insert().values(
                organization_id=UUID(other_organization_id),
                website_url="https://global-job.example",
                status="queued",
            ),
        )
        db.commit()

    summary = client.get("/api/v1/platform-admin/summary")
    organizations = client.get(
        "/api/v1/platform-admin/organizations?page_size=100",
    )
    jobs = client.get("/api/v1/platform-admin/jobs")

    assert client.get("/api/v1/auth/me").json()["user"]["is_platform_admin"]
    assert summary.status_code == 200
    assert summary.json()["organization_count"] >= 3
    assert summary.json()["job_count"] == 1
    assert organizations.status_code == 200
    assert "Second Platform Organization" in {
        organization["name"] for organization in organizations.json()["items"]
    }
    assert jobs.status_code == 200
    assert jobs.json()["total_count"] == 1
    assert jobs.json()["items"][0]["target"] == "https://global-job.example"
    assert jobs.json()["items"][0]["organization_name"] == other_organization_name


def test_regular_user_cannot_view_jobs_or_platform_data(client, monkeypatch):
    invitation = client.post(
        "/api/v1/auth/invitations",
        json={"email": "member@example.test", "role": "user"},
    )
    assert invitation.status_code == 201
    token = parse_qs(
        urlparse(invitation.json()["invitation_url"]).query,
    )["token"][0]

    with TestClient(app) as member:
        accepted = member.post(
            f"/api/v1/auth/invitations/{token}/accept",
            json={
                "first_name": "Test",
                "last_name": "Member",
                "password": "member-password-long-enough",
            },
        )
        assert accepted.status_code == 200
        assert accepted.json()["user"]["is_platform_admin"] is False
        assert member.get("/api/v1/crawler/jobs").status_code == 403
        assert member.get("/api/v1/pagespeed/jobs").status_code == 403
        assert (
            member.get("/api/v1/websites/classification-jobs").status_code
            == 403
        )
        assert (
            member.get("/api/v1/websites/corpus-words/jobs").status_code
            == 403
        )
        assert member.get("/api/v1/platform-admin/users").status_code == 403
        overview = member.get("/api/v1/overview")
        assert overview.status_code == 200
        assert overview.json()["jobs"]["failed_badge_count"] == 0
        assert not any(
            item["id"] == "failed_jobs"
            for item in overview.json()["attention"]
        )
        monkeypatch.setattr(
            settings,
            "platform_admin_emails",
            " MEMBER@example.test ",
        )
        assert member.get("/api/v1/auth/me").json()["user"]["is_platform_admin"]
        assert member.get("/api/v1/platform-admin/users").status_code == 200
