from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.api import websites as websites_api
from conftest import (
    TestingMasterSessionLocal,
    TestingSessionLocal,
    WebsiteCrawl,
    store_test_crawl_document,
)
from app.master_models import (
    MasterCorpusAnalysis,
    MasterCorpusWord,
    MasterHypeStatProfile,
    MasterPageSpeedScan,
    MasterWebsite,
)
from app.models import (
    Contact,
    ExcludedDomain,
    Organization,
    PageSpeedScanJob,
    SearchKeyword,
    ServiceType,
    Website,
    WebsiteCrawlJob,
    WebsiteGroup,
    WebsiteService,
)
from app.services.websites.website_analytics_index import sync_website_analytics_indexes


def _update_master_website(master_website_id, **values):
    with TestingMasterSessionLocal() as db:
        website = db.get(MasterWebsite, master_website_id)
        for key, value in values.items():
            setattr(website, key, value)
        db.commit()


def _add_pagespeed_scan(master_website_id, website_url, strategy, scores, scanned_at):
    with TestingMasterSessionLocal() as db:
        db.add(
            MasterPageSpeedScan(
                id=uuid4(),
                master_website_id=master_website_id,
                website_url=website_url,
                strategy=strategy,
                performance=scores["performance"],
                accessibility=scores["accessibility"],
                best_practices=scores["best-practices"],
                seo=scores["seo"],
                scanned_at=scanned_at,
            )
        )
        db.commit()


def test_registry_page_logs_endpoint_exceptions(client, monkeypatch, caplog):
    def fail_registry_query(*_args, **_kwargs):
        raise RuntimeError("registry query failed")

    monkeypatch.setattr(
        websites_api,
        "get_website_registry_page",
        fail_registry_query,
    )
    caplog.set_level("ERROR", logger="app.api.websites")

    with pytest.raises(RuntimeError, match="registry query failed"):
        client.get("/api/v1/websites/registry-page")

    assert "GET /api/v1/websites/registry-page failed" in caplog.text
    assert "registry query failed" in caplog.text


def test_registry_stats_can_load_separately_from_the_page(client):
    with TestingSessionLocal() as db:
        db.add(
            Website(
                website_url="https://registry-stats.example/",
                domain="registry-stats.example",
                discovery_source="manual",
            )
        )
        db.commit()

    page_response = client.get(
        "/api/v1/websites/registry-page",
        params={"include_counts": "false"},
    )
    stats_response = client.get("/api/v1/websites/registry-stats")

    assert page_response.status_code == 200
    assert page_response.json()["website_count"] == 0
    assert page_response.json()["indexed_count"] == 0
    assert stats_response.status_code == 200
    assert stats_response.json() == {
        "indexed_count": 0,
        "website_count": 1,
    }


def test_registry_page_cursor_pagination(client):
    with TestingSessionLocal() as db:
        older = Website(
            website_url="https://older.example/",
            domain="older.example",
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        newer = Website(
            website_url="https://newer.example/",
            domain="newer.example",
            created_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
        )
        db.add_all([older, newer])
        db.commit()

    first_page = client.get(
        "/api/v1/websites/registry-page",
        params={"limit": 1, "include_counts": "false"},
    )
    assert first_page.status_code == 200
    first_data = first_page.json()
    assert [item["domain"] for item in first_data["items"]] == [
        "newer.example",
    ]
    assert first_data["has_more"] is True
    assert first_data["next_cursor"]

    second_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 1,
            "include_counts": "false",
            "cursor": first_data["next_cursor"],
        },
    )
    assert second_page.status_code == 200
    second_data = second_page.json()
    assert [item["domain"] for item in second_data["items"]] == [
        "older.example",
    ]
    assert second_data["has_more"] is False
    assert second_data["next_cursor"] is None


def test_registry_page_rejects_cursor_with_filters(client):
    response = client.get(
        "/api/v1/websites/registry-page",
        params={"cursor": "invalid", "search": "example"},
    )
    assert response.status_code == 422


def test_websites_endpoint_returns_domain_and_crawl_details(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(
            website_url="https://example.com/",
        )
        db.add(crawl)
        db.flush()
        website = Website(
            website_url=crawl.website_url,
            domain="example.com",
            crawl_id=crawl.id,
            category="saas_corporate_marketing",
            discovery_source="tavily",
            discovery_provider="tavily",
        )
        db.add(website)
        db.flush()
        db.add_all(
            [
                Contact(
                    website_id=website.id,
                    business_email="hello@example.com",
                    business_phone="+1 415 555 0101",
                ),
                Contact(
                    website_id=website.id,
                    business_email="sales@example.com",
                    business_phone=" +1 415 555 0102 ",
                ),
                Contact(
                    website_id=website.id,
                    business_phone="+1 415 555 0101",
                ),
            ]
        )
        db.commit()
        website_id = website.id

    response = client.get("/api/v1/websites")

    assert response.status_code == 200
    website = response.json()[0]
    assert website["id"] == str(website_id)
    assert website["website_url"] == "https://example.com/"
    assert website["domain"] == "example.com"
    assert website["emails"] == ["hello@example.com", "sales@example.com"]
    assert website["phones"] == ["+1 415 555 0101", "+1 415 555 0102"]
    assert website["status"] == "new"
    assert "company_id" not in website
    assert "review_status" not in website
    assert website["crawl_id"] == str(crawl.id)
    assert website["is_crawled"] is True
    assert website["crawl_job_status"] == "succeeded"
    assert website["category"] == "saas_corporate_marketing"
    assert "site_type" not in website
    assert website["discovery_source"] == "tavily"
    assert website["discovery_provider"] == "tavily"
    assert website["created_at"]
    assert website["crawled_at"]
    registry_response = client.get("/api/v1/websites/registry-page")
    assert registry_response.status_code == 200
    assert registry_response.json()["items"][0]["emails"] == website["emails"]
    assert registry_response.json()["items"][0]["phones"] == website["phones"]
    website_parameters = client.get("/openapi.json").json()["paths"][
        "/api/v1/websites"
    ]["get"]["parameters"]
    assert "site_type" not in {
        parameter["name"] for parameter in website_parameters
    }


def test_website_registry_page_filters_by_group(client):
    with TestingSessionLocal() as db:
        grouped_website = Website(
            website_url="https://grouped.example/",
            domain="grouped.example",
        )
        ungrouped_website = Website(
            website_url="https://ungrouped.example/",
            domain="ungrouped.example",
        )
        group = WebsiteGroup(name="Priority websites")
        group.websites.append(grouped_website)
        db.add_all([grouped_website, ungrouped_website, group])
        db.commit()
        group_id = group.id

    response = client.get(
        "/api/v1/websites/registry-page",
        params={"group_id": str(group_id)},
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["total_count"] == 1
    assert [website["domain"] for website in result["items"]] == [
        "grouped.example",
    ]


def test_registry_filters_sorts_and_returns_tld_domain(client):
    with TestingSessionLocal() as db:
        crawls = [
            WebsiteCrawl(website_url="https://shop.example.co.uk/"),
            WebsiteCrawl(website_url="https://example.com/"),
        ]
        db.add_all(crawls)
        db.flush()
        db.add_all(
            [
                Website(
                    website_url="https://shop.example.co.uk/",
                    domain="shop.example.co.uk",
                    tld_domain="co.uk",
                    discovery_source="manual",
                    language="en",
                    crawl_id=crawls[0].id,
                ),
                Website(
                    website_url="https://example.com/",
                    domain="example.com",
                    tld_domain="com",
                    discovery_source="manual",
                    language="fr",
                    crawl_id=crawls[1].id,
                ),
            ]
        )
        db.commit()

    filtered = client.get(
        "/api/v1/websites/registry-page",
        params={"tld_domain": "co.uk"},
    )
    filtered_by_language = client.get(
        "/api/v1/websites/registry-page",
        params={"language": "EN"},
    )
    sorted_response = client.get(
        "/api/v1/websites/registry-page",
        params={"sort_by": "tld_domain", "sort_direction": "ascending"},
    )
    facets = client.get("/api/v1/websites/registry-facets")

    assert filtered.status_code == 200
    assert [item["domain"] for item in filtered.json()["items"]] == [
        "shop.example.co.uk"
    ]
    assert filtered.json()["items"][0]["tld_domain"] == "co.uk"
    assert filtered_by_language.status_code == 200
    assert [
        item["domain"] for item in filtered_by_language.json()["items"]
    ] == ["shop.example.co.uk"]
    assert sorted_response.status_code == 200
    assert [
        item["tld_domain"] for item in sorted_response.json()["items"]
    ] == ["co.uk", "com"]
    assert facets.status_code == 200
    assert facets.json()["tld_domains"] == ["co.uk", "com"]
    assert facets.json()["languages"] == ["en", "fr"]


def test_registry_sorts_by_primary_keyword_and_keeps_missing_last(client):
    with TestingSessionLocal() as db:
        websites = [
            Website(
                website_url="https://beta.example/",
                domain="beta.example",
            ),
            Website(
                website_url="https://alpha.example/",
                domain="alpha.example",
            ),
            Website(
                website_url="https://missing.example/",
                domain="missing.example",
            ),
        ]
        db.add_all(websites)
        db.flush()
        db.add_all(
            [
                MasterCorpusAnalysis(
                    master_website_id=websites[0].master_website_id,
                    algorithm_version=2,
                    source_crawled_at=datetime.now(timezone.utc),
                    computed_at=datetime.now(timezone.utc),
                ),
                MasterCorpusWord(
                    master_website_id=websites[0].master_website_id,
                    word="Beta keyword",
                    score=2,
                    is_phrase=False,
                ),
                MasterCorpusWord(
                    master_website_id=websites[0].master_website_id,
                    word="Secondary",
                    score=1,
                    is_phrase=False,
                ),
                MasterCorpusAnalysis(
                    master_website_id=websites[1].master_website_id,
                    algorithm_version=2,
                    source_crawled_at=datetime.now(timezone.utc),
                    computed_at=datetime.now(timezone.utc),
                ),
                MasterCorpusWord(
                    master_website_id=websites[1].master_website_id,
                    word="alpha keyword",
                    score=3,
                    is_phrase=False,
                ),
            ]
        )
        db.commit()
        master_ids = [website.master_website_id for website in websites]

    sync_website_analytics_indexes(master_ids)

    ascending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 2,
            "offset": 0,
            "sort_by": "keywords",
            "sort_direction": "ascending",
        },
    )
    descending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 2,
            "offset": 0,
            "sort_by": "keywords",
            "sort_direction": "descending",
        },
    )
    second_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 2,
            "offset": 1,
            "sort_by": "keywords",
            "sort_direction": "ascending",
        },
    )

    assert ascending.status_code == 200
    assert [
        item["domain"] for item in ascending.json()["items"]
    ] == ["alpha.example", "beta.example"]
    assert descending.status_code == 200
    assert [
        item["domain"] for item in descending.json()["items"]
    ] == ["beta.example", "alpha.example"]
    assert second_page.status_code == 200
    assert [
        item["domain"] for item in second_page.json()["items"]
    ] == ["beta.example", "missing.example"]


def test_website_services_can_be_replaced_and_are_returned_in_registry(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://services.example/",
            domain="services.example",
        )
        db.add(website)
        db.commit()
        website_id = website.id

    response = client.put(
        f"/api/v1/websites/{website_id}/services",
        json={
            "services": [
                {
                    "service_type": "  Web   design ",
                    "direction": "offers",
                    "amount": "2500.00",
                    "currency_code": "usd",
                    "price_basis": "per_project",
                },
                {
                    "service_type": "SEO",
                    "direction": "seeks",
                    "amount": None,
                    "currency_code": None,
                    "price_basis": None,
                },
            ],
        },
    )

    assert response.status_code == 200
    services = response.json()
    assert len(services) == 2
    services_by_type = {service["service_type"]: service for service in services}
    assert services_by_type["Web design"]["direction"] == "offers"
    assert services_by_type["Web design"]["amount"] == "2500.00"
    assert services_by_type["Web design"]["currency_code"] == "USD"
    assert services_by_type["Web design"]["price_basis"] == "per_project"
    assert services_by_type["SEO"]["direction"] == "seeks"
    assert services_by_type["SEO"]["amount"] is None

    service_types_response = client.get("/api/v1/websites/service-types")
    assert service_types_response.status_code == 200
    assert set(service_types_response.json()) == {"SEO", "Web design"}

    registry_response = client.get("/api/v1/websites/registry-page")
    assert registry_response.status_code == 200
    registry_website = next(
        item
        for item in registry_response.json()["items"]
        if item["id"] == str(website_id)
    )
    assert registry_website["services"] == services

    clear_response = client.put(
        f"/api/v1/websites/{website_id}/services",
        json={"services": []},
    )
    assert clear_response.status_code == 200
    assert clear_response.json() == []
    with TestingSessionLocal() as db:
        assert db.scalars(select(WebsiteService)).all() == []
        assert len(db.scalars(select(ServiceType)).all()) == 2


def test_website_services_require_currency_when_amount_is_set(client):
    response = client.put(
        f"/api/v1/websites/{uuid4()}/services",
        json={
            "services": [
                {
                    "service_type": "Consulting",
                    "direction": "offers",
                    "amount": "100",
                    "currency_code": None,
                    "price_basis": "hourly",
                },
            ],
        },
    )

    assert response.status_code == 422


def test_website_services_route_is_tenant_scoped(client):
    other_organization_id = uuid4()
    with TestingSessionLocal() as db:
        db.add(
            Organization(
                id=other_organization_id,
                name="Another organization",
            )
        )
        website = Website(
            website_url="https://another-tenant.example/",
            domain="another-tenant.example",
        )
        service_type = ServiceType(
            name="Private service type",
            normalized_name="private service type",
        )
        db.add_all([website, service_type])
        db.flush()
        db.add(
            WebsiteService(
                website=website,
                service_type=service_type,
                direction="offers",
            )
        )
        db.commit()
        website_id = website.id
        db.execute(
            update(Website)
            .where(Website.id == website_id)
            .values(organization_id=other_organization_id)
        )
        db.commit()

    service_types_response = client.get("/api/v1/websites/service-types")
    assert service_types_response.status_code == 200
    assert service_types_response.json() == []

    response = client.put(
        f"/api/v1/websites/{website_id}/services",
        json={"services": []},
    )

    assert response.status_code == 404


def test_crawler_jobs_search_status_and_pagination(client):
    with TestingSessionLocal() as db:
        jobs = [
            WebsiteCrawlJob(
                website_url="https://alpha-one.example/",
                status="queued",
            ),
            WebsiteCrawlJob(
                website_url="https://alpha-two.example/",
                status="queued",
            ),
            WebsiteCrawlJob(
                website_url="https://alpha-three.example/",
                status="failed",
            ),
            WebsiteCrawlJob(
                website_url="https://beta.example/",
                status="queued",
            ),
        ]
        db.add_all(jobs)
        db.commit()
        expected_job_ids = {str(job.id) for job in jobs[:2]}

    response = client.get(
        "/api/v1/crawler/jobs",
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


def test_crawler_jobs_search_matches_failure_reason(client):
    with TestingSessionLocal() as db:
        matching_job = WebsiteCrawlJob(
            website_url="https://rendering.example/",
            status="failed",
            error="JavaScript rendering timed out",
        )
        other_failed_job = WebsiteCrawlJob(
            website_url="https://different-error.example/",
            status="failed",
            error="Connection refused",
        )
        db.add_all(
            [
                matching_job,
                other_failed_job,
                WebsiteCrawlJob(
                    website_url="https://queued.example/",
                    status="queued",
                ),
            ]
        )
        db.commit()
        expected_job_id = str(matching_job.id)

    response = client.get(
        "/api/v1/crawler/jobs",
        params={"search": "javascript rendering", "status": "failed"},
    )

    assert response.status_code == 200
    result = response.json()
    assert [job["id"] for job in result["items"]] == [expected_job_id]
    assert result["total_count"] == 1
    assert result["status_counts"] == {"failed": 1}


def test_crawler_job_failure_reason_options_and_filter(client):
    with TestingSessionLocal() as db:
        matching_jobs = [
            WebsiteCrawlJob(
                website_url=f"https://rendering-{index}.example/",
                status="failed",
                error=(
                    f"Crawler could not fetch https://rendering-{index}.example/: "
                    "JavaScript rendering timed out"
                ),
            )
            for index in range(2)
        ]
        db.add_all(
            [
                *matching_jobs,
                WebsiteCrawlJob(
                    website_url="https://blocked.example/",
                    status="failed",
                    error="Crawler could not fetch https://blocked.example/: Access denied",
                ),
                WebsiteCrawlJob(
                    website_url="https://queued.example/",
                    status="queued",
                    error="Should not be an option",
                ),
            ]
        )
        db.commit()
        expected_job_ids = {str(job.id) for job in matching_jobs}

    reasons_response = client.get("/api/v1/crawler/jobs/failure-reasons")
    assert reasons_response.status_code == 200
    assert reasons_response.json() == [
        "Access denied",
        "JavaScript rendering timed out",
    ]

    jobs_response = client.get(
        "/api/v1/crawler/jobs",
        params={
            "failure_reason": "JavaScript rendering timed out",
            "status": "failed",
        },
    )

    assert jobs_response.status_code == 200
    result = jobs_response.json()
    assert {job["id"] for job in result["items"]} == expected_job_ids
    assert result["total_count"] == 2
    assert result["status_counts"] == {"failed": 2}


def test_websites_endpoint_returns_hypestat_table_summaries(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://metrics.example/",
            domain="metrics.example",
        )
        db.add(website)
        db.flush()
        with TestingMasterSessionLocal() as master_db:
            master_db.add(
                MasterHypeStatProfile(
                    master_website_id=website.master_website_id,
                    status="succeeded",
                    raw_payload={
                    "entry": {
                        "domain": "metrics.example",
                        "status": "ok",
                        "data": {
                            "traffic": {
                                "visits_monthly": 2314375,
                                "countries": [
                                    {"country": "India", "visits": 80},
                                    {"name": "United States", "visits": 20},
                                ],
                            },
                            "rank": {
                                "hypestat": 43457,
                                "country": {
                                    "country": "India",
                                    "country_code": "IN",
                                },
                            },
                            "backlinks": {
                                "referring_domains": 403,
                                "by_country": [
                                    {"country": "Singapore", "domains": 191},
                                    {"country": "United States", "domains": 132},
                                ],
                            },
                        },
                    },
                    "meta": {"count": 1},
                    },
                )
            )
            master_db.commit()
        db.commit()
        website_id = website.id

    response = client.get("/api/v1/websites")

    assert response.status_code == 200
    result = next(
        row for row in response.json() if row["id"] == str(website_id)
    )
    assert result["hypestat_monthly_visits"] == 2314375
    assert result["hypestat_referring_domains"] == 403
    assert result["hypestat_global_rank"] == 43457
    assert result["hypestat_country"] == "India"
    assert result["hypestat_referring_domains_by_country"] == [
        {"country": "Singapore", "domains": 191},
        {"country": "United States", "domains": 132},
    ]
    assert result["hypestat_audience_countries"] == [
        "India",
        "United States",
    ]


def test_website_registry_page_includes_current_user_domain_rating(client):
    with TestingSessionLocal() as db:
        websites = []
        for domain in ("ahrefs-dr.example", "no-ahrefs-dr.example"):
            crawl = WebsiteCrawl(
                website_url=f"https://{domain}/",
            )
            db.add(crawl)
            db.flush()
            website = Website(
                website_url=crawl.website_url,
                domain=domain,
                crawl_id=crawl.id,
            )
            if domain == "ahrefs-dr.example":
                website.ahrefs_domain_rating = 42.7
                website.ahrefs_domain_rating_license_url = (
                    "https://ahrefs.com/license"
                )
            db.add(website)
            db.flush()
            if domain == "ahrefs-dr.example":
                _update_master_website(
                    website.master_website_id,
                    ahrefs_domain_rating=42.7,
                    ahrefs_domain_rating_license_url="https://ahrefs.com/license",
                )
            websites.append(website)
        db.commit()
        website_id = websites[0].id
        unrated_website_id = websites[1].id

    response = client.get("/api/v1/websites/registry-page")

    assert response.status_code == 200
    websites = {item["id"]: item for item in response.json()["items"]}
    assert websites[str(website_id)]["ahrefs_domain_rating"] == 42.7
    assert websites[str(unrated_website_id)]["ahrefs_domain_rating"] is None


def test_website_registry_sorts_by_first_email_case_insensitively(client):
    with TestingSessionLocal() as db:
        website_by_domain = {}
        for domain in (
            "zeta.example",
            "beta.example",
            "alpha.example",
            "no-email.example",
        ):
            website = Website(
                website_url=f"https://{domain}/",
                domain=domain,
            )
            db.add(website)
            db.flush()
            website_by_domain[domain] = website

        db.add_all(
            [
                Contact(
                    website_id=website_by_domain["zeta.example"].id,
                    business_email="zeta@example.com",
                ),
                Contact(
                    website_id=website_by_domain["beta.example"].id,
                    business_email="Zulu@example.com",
                ),
                Contact(
                    website_id=website_by_domain["beta.example"].id,
                    business_email="alpha@example.com",
                ),
                Contact(
                    website_id=website_by_domain["alpha.example"].id,
                    business_email="Bravo@example.com",
                ),
            ]
        )
        db.commit()

    ascending = client.get(
        "/api/v1/websites/registry-page",
        params={"sort_by": "emails", "sort_direction": "ascending"},
    )
    descending = client.get(
        "/api/v1/websites/registry-page",
        params={"sort_by": "emails", "sort_direction": "descending"},
    )

    assert ascending.status_code == 200
    assert [row["domain"] for row in ascending.json()["items"]] == [
        "beta.example",
        "alpha.example",
        "zeta.example",
        "no-email.example",
    ]
    assert descending.status_code == 200
    assert [row["domain"] for row in descending.json()["items"]] == [
        "zeta.example",
        "alpha.example",
        "beta.example",
        "no-email.example",
    ]


def test_website_registry_sorts_by_primary_service_and_price(client):
    with TestingSessionLocal() as db:
        rows = [
            ("zeta-service.example", "Zeta service", "2000.00"),
            ("alpha-service.example", "Alpha service", "1200.00"),
            ("beta-service.example", "Beta service", None),
        ]
        for domain, service_name, amount in rows:
            website = Website(
                website_url=f"https://{domain}/",
                domain=domain,
            )
            service_type = ServiceType(
                name=service_name,
                normalized_name=service_name.casefold(),
            )
            db.add_all([website, service_type])
            db.flush()
            db.add(
                WebsiteService(
                    website_id=website.id,
                    service_type_id=service_type.id,
                    direction="offers",
                    amount=Decimal(amount) if amount else None,
                    currency_code="USD" if amount else None,
                )
            )
        db.add(
            Website(
                website_url="https://no-service.example/",
                domain="no-service.example",
            )
        )
        db.commit()

    service_sort = client.get(
        "/api/v1/websites/registry-page",
        params={"sort_by": "service", "sort_direction": "ascending"},
    )
    price_sort = client.get(
        "/api/v1/websites/registry-page",
        params={"sort_by": "service_price", "sort_direction": "ascending"},
    )

    assert service_sort.status_code == 200
    assert [row["domain"] for row in service_sort.json()["items"]] == [
        "alpha-service.example",
        "beta-service.example",
        "zeta-service.example",
        "no-service.example",
    ]
    assert price_sort.status_code == 200
    assert [row["domain"] for row in price_sort.json()["items"][:2]] == [
        "alpha-service.example",
        "zeta-service.example",
    ]
    assert {row["domain"] for row in price_sort.json()["items"][2:]} == {
        "beta-service.example",
        "no-service.example",
    }


def test_website_registry_filters_service_and_price_on_the_same_service(client):
    with TestingSessionLocal() as db:
        websites = {
            domain: Website(
                website_url=f"https://{domain}/",
                domain=domain,
            )
            for domain in (
                "match-service.example",
                "mismatch-service.example",
                "other-service.example",
            )
        }
        types = {
            name: ServiceType(name=name, normalized_name=name.casefold())
            for name in ("Web design", "SEO", "Copywriting")
        }
        db.add_all([*websites.values(), *types.values()])
        db.flush()
        db.add_all(
            [
                WebsiteService(
                    website=websites["match-service.example"],
                    service_type=types["Web design"],
                    direction="offers",
                    amount=Decimal("2500.00"),
                    currency_code="USD",
                    price_basis="per_project",
                ),
                WebsiteService(
                    website=websites["mismatch-service.example"],
                    service_type=types["Web design"],
                    direction="offers",
                    amount=Decimal("100.00"),
                    currency_code="EUR",
                ),
                WebsiteService(
                    website=websites["mismatch-service.example"],
                    service_type=types["SEO"],
                    direction="offers",
                    amount=Decimal("5000.00"),
                    currency_code="USD",
                ),
                WebsiteService(
                    website=websites["other-service.example"],
                    service_type=types["Copywriting"],
                    direction="offers",
                    amount=Decimal("2500.00"),
                    currency_code="USD",
                ),
            ]
        )
        db.commit()

    response = client.get(
        "/api/v1/websites/registry-page",
        params={
            "service_type": "web design",
            "service_direction": "offers",
            "service_currency": "usd",
            "minimum_service_price": "2000",
        },
    )

    assert response.status_code == 200
    assert response.json()["total_count"] == 1
    assert response.json()["items"][0]["domain"] == "match-service.example"

    missing_currency = client.get(
        "/api/v1/websites/registry-page",
        params={"minimum_service_price": "100"},
    )
    assert missing_currency.status_code == 422

    invalid_range = client.get(
        "/api/v1/websites/registry-page",
        params={
            "service_currency": "USD",
            "minimum_service_price": "500",
            "maximum_service_price": "100",
        },
    )
    assert invalid_range.status_code == 422


def test_website_registry_page_filters_and_paginates_on_the_backend(client):
    with TestingSessionLocal() as db:
        for domain, status, topics in [
            ("alpha.example", "qualified", ["saas"]),
            ("bravo.example", "new", ["commerce"]),
            ("charlie.example", "checked", ["saas"]),
        ]:
            crawl = WebsiteCrawl(
                website_url=f"https://{domain}/",
            )
            db.add(crawl)
            db.flush()
            if domain == "alpha.example":
                store_test_crawl_document(
                    db,
                    crawl,
                    pages=[
                        {
                            "url": f"https://{domain}/",
                            "classification_signals": {
                                "page_title": domain,
                                "heading_texts": ["Business"],
                            },
                        }
                    ],
                )
            website = Website(
                website_url=crawl.website_url,
                domain=domain,
                crawl_id=crawl.id,
                site_topic=topics,
                status=status,
                page_type="business_site",
                discovery_source="tavily",
                ahrefs_domain_rating={
                    "alpha.example": 72.5,
                    "bravo.example": 25.0,
                }.get(domain),
            )
            db.add(website)
            db.flush()
            _update_master_website(
                website.master_website_id,
                site_topic=topics,
                category=website.category,
                page_type=website.page_type,
                ahrefs_domain_rating=website.ahrefs_domain_rating,
            )
            if domain == "alpha.example":
                _add_pagespeed_scan(
                    website.master_website_id,
                    website.website_url,
                    "desktop",
                    {
                        "performance": 25,
                        "accessibility": 60,
                        "best-practices": 65,
                        "seo": 70,
                    },
                    datetime(2026, 10, 1, tzinfo=timezone.utc),
                )
                _add_pagespeed_scan(
                    website.master_website_id,
                    website.website_url,
                    "desktop",
                    {
                        "performance": 75,
                        "accessibility": 89,
                        "best-practices": 77,
                        "seo": 100,
                    },
                    datetime(2026, 11, 20, tzinfo=timezone.utc),
                )
                _add_pagespeed_scan(
                    website.master_website_id,
                    website.website_url,
                    "mobile",
                    {
                        "performance": 59,
                        "accessibility": 95,
                        "best-practices": 73,
                        "seo": 100,
                    },
                    datetime(2026, 11, 20, tzinfo=timezone.utc),
                )
            elif domain == "bravo.example":
                _add_pagespeed_scan(
                    website.master_website_id,
                    website.website_url,
                    "desktop",
                    {
                        "performance": 60,
                        "accessibility": 80,
                        "best-practices": 80,
                        "seo": 85,
                    },
                    datetime(2026, 11, 19, tzinfo=timezone.utc),
                )
                _add_pagespeed_scan(
                    website.master_website_id,
                    website.website_url,
                    "mobile",
                    {
                        "performance": 40,
                        "accessibility": 90,
                        "best-practices": 70,
                        "seo": 90,
                    },
                    datetime(2026, 11, 19, tzinfo=timezone.utc),
                )
            if domain == "alpha.example":
                with TestingMasterSessionLocal() as master_db:
                    master_db.add(
                        MasterHypeStatProfile(
                            master_website_id=website.master_website_id,
                            status="succeeded",
                            raw_payload={
                            "entry": {
                                "data": {
                                    "traffic": {
                                        "visits_monthly": 1200,
                                        "countries": [{"country": "India"}],
                                    },
                                    "rank": {
                                        "hypestat": 300,
                                        "country": {"country": "India"},
                                    },
                                    "backlinks": {
                                        "referring_domains": 25,
                                        "by_country": [
                                            {"country": "US", "domains": 10}
                                        ],
                                    },
                                }
                            }
                            },
                        )
                    )
                    master_db.commit()
        db.add(
            Website(
                website_url="https://unindexed.example/",
                domain="unindexed.example",
                site_topic=[],
            )
        )
        db.commit()

    with TestingSessionLocal() as db:
        master_ids = db.scalars(
                select(Website.master_website_id).where(
                    Website.master_website_id.is_not(None)
                )
            ).all()
        sync_website_analytics_indexes(master_ids)

    first_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 1,
            "offset": 0,
            "sort_by": "website",
            "sort_direction": "ascending",
        },
    )
    second_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 1,
            "offset": 1,
            "sort_by": "website",
            "sort_direction": "ascending",
        },
    )
    beyond_last_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 1,
            "offset": 99,
            "sort_by": "website",
            "sort_direction": "ascending",
        },
    )
    uncrawled_search = client.get(
        "/api/v1/websites/registry-page",
        params={"search": "unindexed.example"},
    )

    assert first_page.status_code == 200
    assert first_page.json()["total_count"] == 4
    assert first_page.json()["indexed_count"] == 3
    assert first_page.json()["website_count"] == 4
    assert [row["domain"] for row in first_page.json()["items"]] == [
        "alpha.example"
    ]
    assert [row["domain"] for row in second_page.json()["items"]] == [
        "bravo.example"
    ]
    assert [row["domain"] for row in beyond_last_page.json()["items"]] == [
        "unindexed.example"
    ]
    assert beyond_last_page.json()["items"][0]["is_crawled"] is False
    assert beyond_last_page.json()["items"][0]["crawl_id"] is None
    assert uncrawled_search.json()["total_count"] == 1
    assert uncrawled_search.json()["items"][0]["domain"] == "unindexed.example"
    assert first_page.json()["items"][0]["crawl_signals"] == []
    assert (
        first_page.json()["items"][0]["pagespeed_desktop"]["category_scores"][
            "performance"
        ]
        == 75
    )
    assert first_page.json()["items"][0]["pagespeed_desktop"][
        "scanned_at"
    ].startswith("2026-11-20")
    assert (
        first_page.json()["items"][0]["pagespeed_mobile"]["category_scores"][
            "seo"
        ]
        == 100
    )

    pagespeed_ascending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 4,
            "sort_by": "pagespeed_desktop_performance",
            "sort_direction": "ascending",
        },
    )
    pagespeed_descending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 4,
            "sort_by": "pagespeed_desktop_performance",
            "sort_direction": "descending",
        },
    )
    pagespeed_ascending_domains = [
        row["domain"] for row in pagespeed_ascending.json()["items"]
    ]
    pagespeed_descending_domains = [
        row["domain"] for row in pagespeed_descending.json()["items"]
    ]
    assert pagespeed_ascending_domains[:2] == [
        "bravo.example",
        "alpha.example",
    ]
    assert set(pagespeed_ascending_domains[2:]) == {
        "charlie.example",
        "unindexed.example",
    }
    assert pagespeed_descending_domains[:2] == [
        "alpha.example",
        "bravo.example",
    ]
    assert set(pagespeed_descending_domains[2:]) == {
        "charlie.example",
        "unindexed.example",
    }
    best_practices_sorted = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 4,
            "sort_by": "pagespeed_desktop_best_practices",
            "sort_direction": "descending",
        },
    )
    best_practices_domains = [
        row["domain"] for row in best_practices_sorted.json()["items"]
    ]
    assert best_practices_domains[:2] == ["bravo.example", "alpha.example"]
    assert set(best_practices_domains[2:]) == {
        "charlie.example",
        "unindexed.example",
    }

    dr_ascending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 4,
            "sort_by": "ahrefs_domain_rating",
            "sort_direction": "ascending",
        },
    )
    dr_descending = client.get(
        "/api/v1/websites/registry-page",
        params={
            "limit": 4,
            "sort_by": "ahrefs_domain_rating",
            "sort_direction": "descending",
        },
    )
    dr_ascending_domains = [
        row["domain"] for row in dr_ascending.json()["items"]
    ]
    dr_descending_domains = [
        row["domain"] for row in dr_descending.json()["items"]
    ]
    assert dr_ascending_domains[:2] == ["bravo.example", "alpha.example"]
    assert set(dr_ascending_domains[2:]) == {
        "charlie.example",
        "unindexed.example",
    }
    assert dr_descending_domains[:2] == ["alpha.example", "bravo.example"]
    assert set(dr_descending_domains[2:]) == {
        "charlie.example",
        "unindexed.example",
    }


    filter_cases = [
        ({"status": "qualified"}, 1),
        ({"category": "saas"}, 2),
        ({"discovery_source": "tavily"}, 3),
        ({"minimum_monthly_visits": 1000}, 1),
        ({"minimum_referring_domains": 20}, 1),
        ({"maximum_global_rank": 500}, 1),
        ({"minimum_ahrefs_domain_rating": 50}, 1),
        ({"maximum_ahrefs_domain_rating": 30}, 1),
        (
            {
                "pagespeed_strategy": "desktop",
                "pagespeed_category": "performance",
                "minimum_pagespeed_score": 70,
            },
            1,
        ),
        (
            {
                "pagespeed_strategy": "mobile",
                "pagespeed_category": "seo",
                "minimum_pagespeed_score": 95,
            },
            1,
        ),
        (
            {
                "pagespeed_strategy": "mobile",
                "pagespeed_category": "best-practices",
                "minimum_pagespeed_score": 72,
            },
            1,
        ),
        ({"hypestat_country": "India"}, 1),
        ({"backlink_country": "US"}, 1),
        ({"audience_country": "India"}, 1),
        ({"search": "alpha"}, 1),
    ]
    for filters, total_count in filter_cases:
        filter_response = client.get(
            "/api/v1/websites/registry-page",
            params=filters,
        )
        assert filter_response.status_code == 200
        assert filter_response.json()["total_count"] == total_count, filters

    filtered_page = client.get(
        "/api/v1/websites/registry-page",
        params={
            "status": "qualified",
            "category": "saas",
            "discovery_source": "tavily",
            "minimum_monthly_visits": 1000,
            "minimum_referring_domains": 20,
            "maximum_global_rank": 500,
            "minimum_ahrefs_domain_rating": 70,
            "maximum_ahrefs_domain_rating": 80,
            "pagespeed_strategy": "desktop",
            "pagespeed_category": "performance",
            "minimum_pagespeed_score": 70,
            "maximum_pagespeed_score": 80,
            "hypestat_country": "India",
            "backlink_country": "US",
            "audience_country": "India",
            "search": "alpha",
        },
    )

    assert filtered_page.status_code == 200
    assert filtered_page.json()["total_count"] == 1
    assert [row["domain"] for row in filtered_page.json()["items"]] == [
        "alpha.example"
    ]

    facets = client.get("/api/v1/websites/registry-facets")
    assert facets.status_code == 200
    assert facets.json()["categories"] == ["commerce", "saas"]
    assert facets.json()["discovery_sources"] == ["tavily"]
    assert facets.json()["hypestat_countries"] == ["India"]
    assert facets.json()["backlink_countries"] == ["US"]
    assert facets.json()["audience_countries"] == ["India"]


def test_default_registry_page_paginates_before_master_analytics(
    client,
    monkeypatch,
):
    with TestingSessionLocal() as db:
        for index in range(30):
            db.add(
                Website(
                    website_url=f"https://registry-page-{index}.example/",
                    domain=f"registry-page-{index}.example",
                    created_at=(
                        datetime(2026, 1, 1, tzinfo=timezone.utc)
                        + timedelta(seconds=index)
                    ),
                )
            )
        db.commit()

    page_analytics_lookups = []
    monkeypatch.setattr(
        websites_api,
        "get_master_registry_analytics_by_ids",
        lambda ids: page_analytics_lookups.extend(ids) or {},
    )

    response = client.get("/api/v1/websites/registry-page")

    assert response.status_code == 200
    result = response.json()
    assert result["total_count"] == 30
    assert result["website_count"] == 30
    assert len(result["items"]) == 25
    assert [item["domain"] for item in result["items"]] == [
        f"registry-page-{index}.example"
        for index in reversed(range(5, 30))
    ]
    assert len(page_analytics_lookups) == 25


def test_registry_page_can_skip_counts_and_use_has_more(client):
    created_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with TestingSessionLocal() as db:
        for index, domain in enumerate(("first.example", "second.example")):
            db.add(
                Website(
                    website_url=f"https://{domain}/",
                    domain=domain,
                    created_at=created_at + timedelta(seconds=index),
                )
            )
        db.commit()

    first_page = client.get(
        "/api/v1/websites/registry-page",
        params={"limit": 1, "offset": 0, "include_counts": "false"},
    )
    second_page = client.get(
        "/api/v1/websites/registry-page",
        params={"limit": 1, "offset": 1, "include_counts": "false"},
    )

    assert first_page.status_code == 200
    assert first_page.json()["total_count"] is None
    assert first_page.json()["has_more"] is True
    assert [item["domain"] for item in first_page.json()["items"]] == [
        "second.example"
    ]
    assert second_page.status_code == 200
    assert second_page.json()["total_count"] is None
    assert second_page.json()["has_more"] is False
    assert [item["domain"] for item in second_page.json()["items"]] == [
        "first.example"
    ]


def test_website_registry_hides_excluded_domains_without_deleting_them(client):
    with TestingSessionLocal() as db:
        for domain, topic in [
            ("excluded.example", "hidden-root"),
            ("shop.excluded.example", "hidden-subdomain"),
            ("visible.example", "visible"),
        ]:
            crawl = WebsiteCrawl(
                website_url=f"https://{domain}/",
            )
            db.add(crawl)
            db.flush()
            db.add(
                Website(
                    website_url=crawl.website_url,
                    domain=domain,
                    crawl_id=crawl.id,
                    site_topic=[topic],
                    discovery_source=topic,
                )
            )
        exclusion = ExcludedDomain(
            domain="excluded.example",
            reason="Manual Exclusion",
            source="user",
        )
        db.add(exclusion)
        db.commit()
        exclusion_id = exclusion.id

    response = client.get(
        "/api/v1/websites/registry-page",
        params={"limit": 1, "offset": 0, "sort_by": "website"},
    )
    facets = client.get("/api/v1/websites/registry-facets")

    assert response.status_code == 200
    assert response.json()["total_count"] == 1
    assert response.json()["indexed_count"] == 1
    assert response.json()["website_count"] == 1
    assert [item["domain"] for item in response.json()["items"]] == [
        "visible.example"
    ]
    assert facets.status_code == 200
    assert facets.json()["categories"] == ["visible"]
    assert facets.json()["discovery_sources"] == ["visible"]

    with TestingSessionLocal() as db:
        assert db.scalar(
            select(Website).where(Website.domain == "excluded.example")
        ) is not None
        db.delete(db.get(ExcludedDomain, exclusion_id))
        db.commit()

    restored = client.get("/api/v1/websites/registry-page")
    assert restored.status_code == 200
    assert restored.json()["total_count"] == 3
    assert {item["domain"] for item in restored.json()["items"]} == {
        "excluded.example",
        "shop.excluded.example",
        "visible.example",
    }


def test_job_queue_summaries_return_only_running_and_failed_counts(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://queue.example/",
            domain="queue.example",
        )
        db.add(website)
        db.flush()
        db.add_all(
            [
                WebsiteCrawlJob(
                    website_url=website.website_url,
                    status="running",
                ),
                WebsiteCrawlJob(
                    website_url=website.website_url,
                    status="failed",
                ),
                WebsiteCrawlJob(
                    website_url=website.website_url,
                    status="succeeded",
                ),
                PageSpeedScanJob(
                    website_id=website.id,
                    website_url=website.website_url,
                    strategy="mobile",
                    status="running",
                ),
                PageSpeedScanJob(
                    website_id=website.id,
                    website_url=website.website_url,
                    strategy="desktop",
                    status="failed",
                ),
                PageSpeedScanJob(
                    website_id=website.id,
                    website_url=website.website_url,
                    strategy="mobile",
                    status="succeeded",
                ),
            ]
        )
        db.commit()

    crawler_summary = client.get("/api/v1/crawler/jobs/summary")
    pagespeed_summary = client.get("/api/v1/pagespeed/jobs/summary")

    assert crawler_summary.status_code == 200
    assert crawler_summary.json() == {
        "running_count": 1,
        "failed_count": 1,
    }
    assert pagespeed_summary.status_code == 200
    assert pagespeed_summary.json() == {
        "running_count": 1,
        "failed_count": 1,
    }


def test_website_detail_includes_crawl_content_signals_and_job_history(client):
    with TestingSessionLocal() as db:
        crawl = WebsiteCrawl(
            website_url="https://detail.example/",
        )
        db.add(crawl)
        db.flush()
        store_test_crawl_document(
            db,
            crawl,
            site_type="ecommerce_retail",
            home_page_url="https://detail.example/",
            home_content="Welcome to the store.",
            about_page_url="https://detail.example/about",
            about_content="About the store.",
            social_links=["https://social.example/detail"],
            pages=[
                {
                    "url": "https://detail.example/",
                    "rendering_mode": "chromium",
                    "classification_signals": {
                        "page_title": "Detail Store",
                        "json_ld_scripts": ['{"@type":"Store"}'],
                        "cta_texts": ["Shop now"],
                    },
                },
            ],
        )
        website = Website(
            website_url=crawl.website_url,
            domain="detail.example",
            crawl_id=crawl.id,
            category="ecommerce_retail",
            page_type="ecommerce",
            site_topic=["home goods"],
            language="en",
            discovery_source="tavily",
            discovery_provider="tavily",
        )
        db.add(website)
        db.flush()
        db.add(
            Contact(
                website_id=website.id,
                business_email="hello@detail.example",
            )
        )
        website.search_keywords.append(
            SearchKeyword(
                keyword="home goods manufacturers",
                searched_at=datetime(2026, 1, 3, tzinfo=timezone.utc),
            )
        )
        db.add_all(
            [
                WebsiteCrawlJob(
                    website_url=website.website_url,
                    status="failed",
                    attempts=2,
                    error="Temporary failure",
                    created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                ),
                WebsiteCrawlJob(
                    website_url=website.website_url,
                    status="succeeded",
                    attempts=1,
                    crawl_id=crawl.id,
                    created_at=datetime(2026, 1, 2, tzinfo=timezone.utc),
                ),
            ]
        )
        db.commit()
        website_id = website.id

    response = client.get(f"/api/v1/websites/{website_id}")

    assert response.status_code == 200
    result = response.json()
    assert result["website"]["domain"] == "detail.example"
    assert result["website"]["status"] == "new"
    assert result["website"]["crawl_job_status"] == "succeeded"
    assert result["crawl"]["home_content"] == "Welcome to the store."
    assert result["crawl"]["about_content"] == "About the store."
    assert "emails" not in result["crawl"]
    assert [contact["business_email"] for contact in result["contacts"]] == [
        "hello@detail.example"
    ]
    assert result["crawl"]["social_links"] == [
        "https://social.example/detail",
    ]
    assert (
        result["crawl"]["classification_signals"][0]
        ["classification_signals"]["json_ld_scripts"]
        == ['{"@type":"Store"}']
    )
    assert [job["status"] for job in result["crawl_jobs"]] == [
        "succeeded",
        "failed",
    ]
    assert result["crawl_jobs"][1]["error"] == "Temporary failure"
    assert len(result["discovery_keywords"]) == 1
    assert result["discovery_keywords"][0]["keyword"] == (
        "home goods manufacturers"
    )
    assert result["discovery_keywords"][0]["searched_at"].startswith(
        "2026-01-03T00:00:00"
    )


def test_website_detail_returns_404_for_unknown_id(client):
    response = client.get(f"/api/v1/websites/{uuid4()}")

    assert response.status_code == 404


def test_website_notes_can_be_saved_updated_and_cleared(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://notes.example/",
            domain="notes.example",
        )
        db.add(website)
        db.commit()
        website_id = website.id

    saved = client.patch(
        f"/api/v1/websites/{website_id}/notes",
        json={
            "notes": (
                "  <p><strong>Follow up</strong> with the sales team.</p>"
                '<script>alert("unsafe")</script>'
                '<a href="javascript:alert(1)">link</a>  '
            ),
        },
    )

    assert saved.status_code == 200
    assert saved.json() == {
        "notes": (
            '<p><strong>Follow up</strong> with the sales team.</p>'
            'alert("unsafe")'
            "<a>link</a>"
        ),
    }

    detail = client.get(f"/api/v1/websites/{website_id}")
    assert detail.status_code == 200
    assert detail.json()["notes"] == saved.json()["notes"]

    updated = client.patch(
        f"/api/v1/websites/{website_id}/notes",
        json={"notes": "Review pricing before outreach."},
    )
    assert updated.status_code == 200
    assert updated.json() == {"notes": "Review pricing before outreach."}

    cleared = client.patch(
        f"/api/v1/websites/{website_id}/notes",
        json={"notes": "   "},
    )
    assert cleared.status_code == 200
    assert cleared.json() == {"notes": None}

    too_long = client.patch(
        f"/api/v1/websites/{website_id}/notes",
        json={"notes": "x" * 20_001},
    )
    assert too_long.status_code == 422


def test_website_detail_includes_only_pagespeed_scores(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://speed.example/",
            domain="speed.example",
        )
        other_website = Website(
            website_url="https://other-speed.example/",
            domain="other-speed.example",
        )
        db.add(website)
        db.add(other_website)
        db.flush()
        scan_id = uuid4()
        with TestingMasterSessionLocal() as master_db:
            master_db.add(
                MasterPageSpeedScan(
                    id=scan_id,
                    master_website_id=website.master_website_id,
                    website_url=website.website_url,
                    strategy="mobile",
                    performance=87,
                    accessibility=96,
                    best_practices=100,
                    seo=91,
                    scanned_at=datetime(2026, 1, 4, tzinfo=timezone.utc),
                )
            )
            master_db.commit()
        db.commit()
        website_id = website.id
        other_website_id = other_website.id

    response = client.get(f"/api/v1/websites/{website_id}")

    assert response.status_code == 200
    summaries = response.json()["pagespeed_scans"]
    assert len(summaries) == 1
    assert summaries[0]["id"] == str(scan_id)
    assert summaries[0]["strategy"] == "mobile"
    assert summaries[0]["category_scores"]["performance"] == 87

    scan_response = client.get(
        f"/api/v1/websites/{website_id}/pagespeed-scans/{scan_id}"
    )
    assert scan_response.status_code == 200
    assert "report" not in scan_response.json()
    assert set(scan_response.json()["category_scores"]) == {
        "performance",
        "accessibility",
        "best-practices",
        "seo",
    }

    unrelated_scan_response = client.get(
        f"/api/v1/websites/{other_website_id}/pagespeed-scans/{scan_id}"
    )
    assert unrelated_scan_response.status_code == 404


