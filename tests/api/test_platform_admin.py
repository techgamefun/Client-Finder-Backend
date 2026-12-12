from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.master_models import (
    MasterCorpusAnalysis,
    MasterCorpusWord,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsite,
    MasterWebsiteCrawl,
)
from app.models import WebsiteCrawlJob
from app.models import (
    AuthRefreshSession,
    ConnectedGmailAccount,
    Organization,
    OrganizationMembership,
    User,
)
from conftest import TestingMasterSessionLocal, TestingSessionLocal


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
    crawler_jobs = client.get(
        "/api/v1/platform-admin/jobs?job_type=crawler",
    )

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
    assert jobs.json()["type_counts"]["crawler"] == 1
    assert jobs.json()["status_counts"] == {"queued": 1}
    assert crawler_jobs.status_code == 200
    assert crawler_jobs.json()["total_count"] == 1
    assert crawler_jobs.json()["status_counts"] == {"queued": 1}
    assert all(
        job["job_type"] == "crawler"
        for job in crawler_jobs.json()["items"]
    )
    assert jobs.json()["items"][0]["organization_name"] == other_organization_name
    assert client.get("/api/v1/overview").status_code == 403
    assert client.get("/api/v1/discovery/search").status_code == 403
    assert client.get("/api/v1/websites").status_code == 403
    assert client.get("/api/v1/gmail/accounts").status_code == 403
    assert client.get("/api/v1/excluded-domains").status_code == 403
    assert client.get("/api/v1/crawler/jobs").status_code == 403
    assert client.get("/api/v1/pagespeed/jobs").status_code == 403
    assert client.get("/api/v1/email-suppressions").status_code == 403


def test_platform_admin_can_add_and_list_master_websites(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.platform_admin.get_master_session",
        lambda: TestingMasterSessionLocal(),
    )

    created = client.post(
        "/api/v1/platform-admin/websites",
        json={"website_url": "https://Example.org/some/path"},
    )
    website_id = UUID(created.json()["id"])
    crawled_at = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
    with TestingMasterSessionLocal() as db:
        website = db.get(MasterWebsite, website_id)
        assert website is not None
        website.page_type = "business_site"
        website.content_rating = "ALL_AGES"
        website.content_tags = ["gambling"]
        website.site_topic = ["analytics"]
        website.language = "en"
        db.add(
            MasterWebsiteCrawl(
                id=UUID("11111111-1111-4111-8111-111111111111"),
                master_website_id=website_id,
                website_url=website.website_url,
                source="crawler",
                crawled_at=crawled_at,
            ),
        )
        db.add(
            MasterCorpusAnalysis(
                master_website_id=website_id,
                algorithm_version=2,
                source_crawled_at=crawled_at,
                computed_at=crawled_at,
            ),
        )
        db.add_all(
            [
                MasterCorpusWord(
                    master_website_id=website_id,
                    word="analytics",
                    score=0.9,
                    is_phrase=False,
                ),
                MasterCorpusWord(
                    master_website_id=website_id,
                    word="business intelligence",
                    score=0.8,
                    is_phrase=True,
                ),
            ],
        )
        db.add(
            MasterHypeStatProfile(
                master_website_id=website_id,
                status="succeeded",
                monthly_visits=1234,
                referring_domains=56,
                global_rank=789,
                country="US",
                backlink_countries=[{"country": "US", "domains": 56}],
                audience_countries=["US", "CA"],
            ),
        )
        db.add_all(
            [
                MasterPageSpeedScan(
                    id=UUID("22222222-2222-4222-8222-222222222222"),
                    master_website_id=website_id,
                    website_url=website.website_url,
                    strategy="desktop",
                    performance=91,
                    accessibility=92,
                    best_practices=93,
                    seo=94,
                    scanned_at=crawled_at,
                ),
                MasterPageSpeedScan(
                    id=UUID("33333333-3333-4333-8333-333333333333"),
                    master_website_id=website_id,
                    website_url=website.website_url,
                    strategy="mobile",
                    performance=81,
                    accessibility=82,
                    best_practices=83,
                    seo=84,
                    scanned_at=crawled_at,
                ),
            ],
        )
        db.commit()

    listed = client.get(
        "/api/v1/platform-admin/websites?search=example.org",
    )
    duplicate = client.post(
        "/api/v1/platform-admin/websites",
        json={"website_url": "example.org"},
    )
    invalid = client.post(
        "/api/v1/platform-admin/websites",
        json={"website_url": "not a website"},
    )

    assert created.status_code == 201
    assert created.json()["domain"] == "example.org"
    assert created.json()["website_url"] == "https://example.org/"
    assert listed.status_code == 200
    assert listed.json()["total_count"] == 1
    assert listed.json()["items"][0]["id"] == created.json()["id"]
    item = listed.json()["items"][0]
    assert item["content_rating"] == "ALL_AGES"
    assert item["content_tags"] == ["gambling"]
    assert item["site_topic"] == ["analytics"]
    assert item["keywords"] == ["analytics", "business intelligence"]
    assert item["language"] == "en"
    assert item["crawled_at"].startswith("2026-01-02T03:04:00")
    assert item["hypestat_monthly_visits"] == 1234
    assert item["hypestat_referring_domains"] == 56
    assert item["hypestat_global_rank"] == 789
    assert item["hypestat_country"] == "US"
    assert item["hypestat_backlink_countries"] == [
        {"country": "US", "domains": 56},
    ]
    assert item["hypestat_audience_countries"] == ["US", "CA"]
    assert item["pagespeed_desktop"] == {
        "performance": 91,
        "accessibility": 92,
        "best_practices": 93,
        "seo": 94,
    }
    assert item["pagespeed_mobile"] == {
        "performance": 81,
        "accessibility": 82,
        "best_practices": 83,
        "seo": 84,
    }
    assert not {
        "emails",
        "phones",
        "outreach_from_email",
        "services",
        "status",
    }.intersection(item)
    assert duplicate.status_code == 409
    assert invalid.status_code == 422


def test_platform_admin_can_deactivate_reactivate_and_delete_users(client):
    session = client.get("/api/v1/auth/me").json()
    user = User(
        organization_id=UUID(session["organization_id"]),
        email="manageable-user@example.test",
        password_hash="not-a-login-password",
        role="user",
    )
    with TestingSessionLocal() as db:
        db.add(user)
        db.flush()
        db.add(
            AuthRefreshSession(
                user_id=user.id,
                token_hash="a" * 64,
                expires_at=datetime.now(timezone.utc),
            ),
        )
        db.add(
            OrganizationMembership(
                organization_id=UUID(session["organization_id"]),
                user_id=user.id,
                role="user",
            ),
        )
        db.commit()
        user_id = user.id
        assert db.get(User, user_id) is not None

    listed = client.get("/api/v1/platform-admin/users")
    assert any(item["id"] == str(user_id) for item in listed.json()["items"])
    deactivated = client.patch(
        f"/api/v1/platform-admin/users/{user_id}/status",
        json={"is_active": False},
    )
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["is_active"] is False
    with TestingSessionLocal() as db:
        assert db.get(User, user_id).auth_version == 1
        assert db.execute(
            AuthRefreshSession.__table__.select().where(
                AuthRefreshSession.user_id == user_id,
            ),
        ).first() is None

    reactivated = client.patch(
        f"/api/v1/platform-admin/users/{user_id}/status",
        json={"is_active": True},
    )
    assert reactivated.status_code == 200
    assert reactivated.json()["is_active"] is True
    with TestingSessionLocal() as db:
        assert db.get(User, user_id).auth_version == 2

    deleted = client.delete(f"/api/v1/platform-admin/users/{user_id}")

    assert deleted.status_code == 204
    with TestingSessionLocal() as db:
        assert db.execute(
            User.__table__.select().where(User.id == user_id),
        ).first() is None


def test_platform_admin_user_actions_protect_self_and_last_org_admin(client):
    session = client.get("/api/v1/auth/me").json()
    user = User(
        organization_id=UUID(session["organization_id"]),
        email="sole-org-admin@example.test",
        password_hash="not-a-login-password",
        role="admin",
    )
    organization = Organization(name="Sole-admin organization")
    with TestingSessionLocal() as db:
        db.add_all([user, organization])
        db.flush()
        db.add(
            OrganizationMembership(
                organization_id=organization.id,
                user_id=user.id,
                role="admin",
            ),
        )
        db.commit()
        user_id = user.id

    deactivated = client.patch(
        f"/api/v1/platform-admin/users/{user_id}/status",
        json={"is_active": False},
    )
    self_deactivated = client.patch(
        f"/api/v1/platform-admin/users/{session['user']['id']}/status",
        json={"is_active": False},
    )
    self_deleted = client.delete(
        f"/api/v1/platform-admin/users/{session['user']['id']}",
    )
    last_admin_deleted = client.delete(
        f"/api/v1/platform-admin/users/{user_id}",
    )

    assert deactivated.status_code == 409
    assert "last active organization administrator" in deactivated.json()["detail"]
    assert self_deactivated.status_code == 409
    assert self_deleted.status_code == 409
    assert last_admin_deleted.status_code == 409


def test_platform_admin_cannot_delete_user_with_owned_gmail_account(client):
    session = client.get("/api/v1/auth/me").json()
    user = User(
        organization_id=UUID(session["organization_id"]),
        email="gmail-owner@example.test",
        password_hash="not-a-login-password",
        role="user",
    )
    with TestingSessionLocal() as db:
        db.add(user)
        db.flush()
        db.add(
            OrganizationMembership(
                organization_id=UUID(session["organization_id"]),
                user_id=user.id,
                role="user",
            ),
        )
        db.add(
            ConnectedGmailAccount(
                org_id=UUID(session["organization_id"]),
                owner_user_id=user.id,
                email_address=user.email,
                google_account_id="gmail-owner-google-id",
                encrypted_refresh_token="encrypted-token",
                token_updated_at=datetime.now(timezone.utc),
            ),
        )
        db.commit()
        user_id = user.id

    response = client.delete(f"/api/v1/platform-admin/users/{user_id}")

    assert response.status_code == 409
    assert "protected Gmail accounts" in response.json()["detail"]
    with TestingSessionLocal() as db:
        assert db.get(User, user_id) is not None


def test_platform_admin_can_bulk_delete_master_websites(client, monkeypatch):
    monkeypatch.setattr(
        "app.api.platform_admin.get_master_session",
        lambda: TestingMasterSessionLocal(),
    )
    deleted_website = MasterWebsite(
        domain="delete.example.com",
        website_url="https://delete.example.com/",
    )
    retained_website = MasterWebsite(
        domain="keep.example.com",
        website_url="https://keep.example.com/",
    )
    with TestingMasterSessionLocal() as db:
        db.add_all([deleted_website, retained_website])
        db.flush()
        db.add(
            MasterHypeStatProfile(
                master_website_id=deleted_website.id,
                status="succeeded",
                monthly_visits=100,
                referring_domains=10,
                global_rank=1,
                country="US",
            ),
        )
        db.commit()
        deleted_website_id = deleted_website.id
        retained_website_id = retained_website.id

    response = client.request(
        "DELETE",
        "/api/v1/platform-admin/websites",
        json={"website_ids": [str(deleted_website_id)]},
    )

    assert response.status_code == 200
    assert response.json() == {"deleted_count": 1}
    with TestingMasterSessionLocal() as db:
        assert db.get(MasterWebsite, deleted_website_id) is None
        assert db.get(MasterHypeStatProfile, deleted_website_id) is None
        assert db.get(MasterWebsite, retained_website_id) is not None


def test_platform_admin_website_filters_sort_and_range_validation(
    client,
    monkeypatch,
):
    monkeypatch.setattr(
        "app.api.platform_admin.get_master_session",
        lambda: TestingMasterSessionLocal(),
    )
    crawled_at = datetime(2026, 1, 2, 3, 4, tzinfo=timezone.utc)
    with TestingMasterSessionLocal() as db:
        alpha = MasterWebsite(
            domain="alpha.example.com",
            website_url="https://alpha.example.com/",
            category="saas",
            page_type="business_site",
            content_tags=["software"],
            language="en",
            ahrefs_domain_rating=70,
        )
        beta = MasterWebsite(
            domain="beta.example.org",
            website_url="https://beta.example.org/",
            category="blog",
            page_type="article",
            content_tags=["news"],
            language="fr",
            ahrefs_domain_rating=40,
        )
        db.add_all([alpha, beta])
        db.flush()
        db.add_all(
            [
                MasterHypeStatProfile(
                    master_website_id=alpha.id,
                    status="succeeded",
                    monthly_visits=500,
                    referring_domains=25,
                    global_rank=100,
                    country="US",
                    backlink_countries=[{"country": "US", "domains": 25}],
                    audience_countries=["CA"],
                ),
                MasterHypeStatProfile(
                    master_website_id=beta.id,
                    status="succeeded",
                    monthly_visits=100,
                    referring_domains=5,
                    global_rank=500,
                    country="GB",
                    backlink_countries=[{"country": "GB", "domains": 5}],
                    audience_countries=["GB"],
                ),
                MasterPageSpeedScan(
                    id=UUID("44444444-4444-4444-8444-444444444444"),
                    master_website_id=alpha.id,
                    website_url=alpha.website_url,
                    strategy="desktop",
                    performance=85,
                    accessibility=90,
                    best_practices=91,
                    seo=92,
                    scanned_at=crawled_at,
                ),
                MasterPageSpeedScan(
                    id=UUID("55555555-5555-4555-8555-555555555555"),
                    master_website_id=beta.id,
                    website_url=beta.website_url,
                    strategy="desktop",
                    performance=45,
                    accessibility=50,
                    best_practices=55,
                    seo=60,
                    scanned_at=crawled_at,
                ),
            ],
        )
        db.commit()

    filtered = client.get(
        "/api/v1/platform-admin/websites",
        params={
            "category": "saas",
            "page_type": "business_site",
            "content_tags": ["software"],
            "language": "en",
            "tld_domain": "com",
            "minimum_monthly_visits": 400,
            "minimum_referring_domains": 20,
            "maximum_global_rank": 200,
            "minimum_ahrefs_domain_rating": 60,
            "hypestat_country": "US",
            "backlink_country": "US",
            "audience_country": "CA",
            "pagespeed_strategy": "desktop",
            "pagespeed_category": "performance",
            "minimum_pagespeed_score": 80,
        },
    )
    sorted_websites = client.get(
        "/api/v1/platform-admin/websites",
        params={
            "sort_by": "website",
            "sort_direction": "descending",
        },
    )
    sortable_columns = (
        "website",
        "keywords",
        "website_type",
        "content_rating",
        "content_tags",
        "site_topic",
        "language",
        "crawled_at",
        "hypestat_monthly_visits",
        "hypestat_referring_domains",
        "hypestat_global_rank",
        "hypestat_country",
        "hypestat_backlink_countries",
        "hypestat_audience_countries",
        "ahrefs_domain_rating",
        "pagespeed_desktop_performance",
        "pagespeed_desktop_accessibility",
        "pagespeed_desktop_best_practices",
        "pagespeed_desktop_seo",
        "pagespeed_mobile_performance",
        "pagespeed_mobile_accessibility",
        "pagespeed_mobile_best_practices",
        "pagespeed_mobile_seo",
    )
    sorted_by_each_column = [
        client.get(
            "/api/v1/platform-admin/websites",
            params={"sort_by": sort_key},
        )
        for sort_key in sortable_columns
    ]
    invalid_ahrefs_range = client.get(
        "/api/v1/platform-admin/websites",
        params={
            "minimum_ahrefs_domain_rating": 80,
            "maximum_ahrefs_domain_rating": 50,
        },
    )
    invalid_pagespeed_range = client.get(
        "/api/v1/platform-admin/websites",
        params={
            "pagespeed_strategy": "desktop",
            "pagespeed_category": "performance",
            "minimum_pagespeed_score": 90,
            "maximum_pagespeed_score": 70,
        },
    )
    missing_pagespeed_dimensions = client.get(
        "/api/v1/platform-admin/websites",
        params={"minimum_pagespeed_score": 80},
    )

    assert filtered.status_code == 200
    assert filtered.json()["total_count"] == 1
    assert filtered.json()["items"][0]["domain"] == "alpha.example.com"
    assert sorted_websites.status_code == 200
    assert [
        item["domain"] for item in sorted_websites.json()["items"]
    ] == ["beta.example.org", "alpha.example.com"]
    assert all(
        response.status_code == 200 for response in sorted_by_each_column
    )
    assert invalid_ahrefs_range.status_code == 422
    assert invalid_pagespeed_range.status_code == 422
    assert missing_pagespeed_dimensions.status_code == 422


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
        assert member.get("/api/v1/platform-admin/websites").status_code == 403
        assert (
            member.patch(
                f"/api/v1/platform-admin/users/{UUID(int=1)}/status",
                json={"is_active": False},
            ).status_code
            == 403
        )
        assert (
            member.delete(
                f"/api/v1/platform-admin/users/{UUID(int=1)}",
            ).status_code
            == 403
        )
        assert (
            member.post(
                "/api/v1/platform-admin/websites",
                json={"website_url": "example.org"},
            ).status_code
            == 403
        )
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
