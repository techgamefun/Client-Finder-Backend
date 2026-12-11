from sqlalchemy import select
from uuid import uuid4

from app.models import Contact, Website
from conftest import WebsiteCrawl
from app.services.crawl.crawl_storage import (
    load_crawl_document,
    load_crawl_response,
    new_crawl_object_key,
)
from app.services.crawl.website_crawl import CrawlData, _persist_crawl
from app.services.websites.website_registry import website_favicon_url
from conftest import TestingSessionLocal


def test_new_crawl_object_keys_are_not_organization_scoped():
    crawl_id = uuid4()

    assert new_crawl_object_key(crawl_id).startswith(
        f"website-crawls/{crawl_id}/"
    )


def test_crawl_data_parses_site_type_from_crawler_response():
    data = CrawlData.model_validate(
        {
            "website_url": "https://example.com/",
            "site_type": "news_editorial",
            "website_topics": ["real estate", "property management"],
            "language": "fr-CA",
            "about_page_url": None,
            "about_content": None,
            "contact_page_url": None,
            "contact_content": None,
            "goals_page_url": None,
            "goals_content": None,
        }
    )

    assert data.site_type == "news_editorial"
    assert data.website_topics == ["real estate", "property management"]
    assert data.language == "fr-CA"


def test_persist_crawl_stores_home_blog_and_service_pages(client):
    data = CrawlData(
        website_url="https://example.com/",
        site_type="news_editorial",
        website_topics=["real estate", "property management"],
        language="fr-CA",
        home_page_url="https://example.com/",
        home_content="Welcome to Example.",
        about_page_url=None,
        about_content=None,
        blog_page_url="https://example.com/blog",
        blog_content="Company updates.",
        service_page_url="https://example.com/services",
        service_content="Our services.",
        contact_page_url=None,
        contact_content=None,
        goals_page_url=None,
        goals_content=None,
    )

    with TestingSessionLocal() as db:
        crawl = _persist_crawl(data, db)
        response = load_crawl_response(crawl)
        website = db.scalar(
            select(Website).where(Website.website_url == data.website_url)
        )

    assert response.home_page_url == "https://example.com/"
    assert response.site_type == "news_editorial"
    assert response.source == "crawler"
    assert response.home_content == "Welcome to Example."
    assert response.blog_page_url == "https://example.com/blog"
    assert response.blog_content == "Company updates."
    assert response.service_page_url == "https://example.com/services"
    assert response.service_content == "Our services."
    assert website is not None
    assert website.favicon_url == website_favicon_url(data.website_url)
    assert website.language == "fr-CA"
    assert website.site_topic == ["real estate", "property management"]
    document = load_crawl_document(crawl.page_data_object_key)
    assert not {
        "site_type",
        "website_topics",
        "language",
        "emails",
        "phones",
    }.intersection(document)


def test_persist_crawl_saves_contacts_without_copying_them_to_crawl(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://example.com/",
            domain="example.com",
        )
        db.add(website)
        db.commit()
        website_id = website.id

        data = CrawlData(
            website_url="https://example.com/",
            about_page_url=None,
            about_content=None,
            contact_page_url=None,
            contact_content=None,
            goals_page_url=None,
            goals_content=None,
            emails=["hello@example.com", "HELLO@example.com"],
            phones=["+1 (555) 0100", "15550100"],
        )
        crawl = _persist_crawl(data, db)
        response = load_crawl_response(crawl)
        _persist_crawl(data, db)
        contacts = db.scalars(
            select(Contact).where(Contact.website_id == website_id)
        ).all()

    assert not hasattr(response, "emails")
    assert not hasattr(response, "phones")
    document = load_crawl_document(crawl.page_data_object_key)
    assert "emails" not in document
    assert "phones" not in document
    assert len(contacts) == 2
    assert {contact.business_email for contact in contacts if contact.business_email} == {
        "hello@example.com",
    }
    assert {contact.business_phone for contact in contacts if contact.business_phone} == {
        "+1 (555) 0100",
    }


def test_persist_crawl_does_not_replace_existing_site_topics(client):
    with TestingSessionLocal() as db:
        db.add(
            Website(
                website_url="https://example.com/",
                domain="example.com",
                site_topic=["manually reviewed topic"],
            )
        )
        db.commit()
        data = CrawlData(
            website_url="https://example.com/",
            site_type="news_editorial",
            website_topics=["automatically inferred topic"],
            about_page_url=None,
            about_content=None,
            contact_page_url=None,
            contact_content=None,
            goals_page_url=None,
            goals_content=None,
        )
        _persist_crawl(data, db)
        website = db.scalar(
            select(Website).where(Website.website_url == data.website_url)
        )

    assert website is not None
    assert website.site_topic == ["manually reviewed topic"]


def test_persist_crawl_stores_classification_signals(client):
    features = {
        "og_type": "website",
        "generator": "Shopify",
        "json_ld_scripts": ['{"@type":"Product","name":"Widget"}'],
        "json_ld_schema_types": ["product", "website"],
        "microdata_schema_types": ["product"],
        "heading_texts": ["Widget"],
        "first_paragraph_text": "The best widget.",
        "article_count": 2,
        "password_input_count": 1,
        "shopping_elements": {"product_schema": 1, "price_elements": 1},
        "nav_link_texts": ["Shop"],
        "footer_link_texts": ["Terms"],
        "header_link_texts": ["Log in"],
        "cta_texts": ["Add to Cart"],
        "url_path_patterns": ["/products"],
    }
    data = CrawlData.model_validate(
        {
            "website_url": "https://example.com/",
            "about_page_url": None,
            "about_content": None,
            "contact_page_url": None,
            "contact_content": None,
            "goals_page_url": None,
            "goals_content": None,
            "pages": [
                {
                    "url": "https://example.com/products/widget",
                    "rendering_mode": "http_only",
                    "title": "Widget",
                    "text": "Product details",
                    "classification_signals": features,
                }
            ],
        }
    )

    with TestingSessionLocal() as db:
        crawl = _persist_crawl(data, db)
        response = load_crawl_response(crawl)

    document = load_crawl_document(crawl.page_data_object_key)
    assert len(document["pages"]) == 1
    assert document["pages"][0]["url"] == (
        "https://example.com/products/widget"
    )
    assert (
        document["pages"][0]["classification_signals"]["og_type"]
        == "website"
    )
    assert response.classification_signals[0].url == (
        "https://example.com/products/widget"
    )
    assert response.classification_signals[0].rendering_mode == "http_only"
    assert (
        response.classification_signals[0].classification_signals.og_type
        == "website"
    )
    assert (
        response.classification_signals[0]
        .classification_signals.shopping_elements["product_schema"]
        == 1
    )
    assert (
        response.classification_signals[0]
        .classification_signals.json_ld_scripts[0]
        == '{"@type":"Product","name":"Widget"}'
    )
    assert (
        response.classification_signals[0]
        .classification_signals.footer_link_texts
        == ["Terms"]
    )
    assert (
        response.classification_signals[0]
        .classification_signals.first_paragraph_text
        == "The best widget."
    )


def test_persist_crawl_keeps_http_diagnostics_for_pages_without_signals(client):
    data = CrawlData.model_validate(
        {
            "website_url": "https://example.com/",
            "about_page_url": None,
            "about_content": None,
            "contact_page_url": None,
            "contact_content": None,
            "goals_page_url": None,
            "goals_content": None,
            "pages": [
                {
                    "url": "https://example.com/",
                    "status_code": 200,
                    "rendering_mode": "http_only",
                    "classification_signals": {"page_title": "Example"},
                },
                {
                    "url": "https://example.com/contact",
                    "status_code": 404,
                    "error": "The server returned HTTP 404 (Not Found).",
                },
                {
                    "url": "https://example.com/private",
                    "status_code": 0,
                    "error": "The request timed out.",
                },
            ],
        }
    )

    with TestingSessionLocal() as db:
        crawl = _persist_crawl(data, db)
        response = load_crawl_response(crawl)

    assert response.classification_signals[0].status_code == 200
    assert response.classification_signals[1].status_code == 404
    assert response.classification_signals[1].error == (
        "The server returned HTTP 404 (Not Found)."
    )
    assert response.classification_signals[1].classification_signals is None
    assert response.classification_signals[2].status_code is None
    assert response.classification_signals[2].error == "The request timed out."


def test_persist_crawl_preserves_site_type_if_older_crawler_omits_it(client):
    data = CrawlData(
        website_url="https://example.com/",
        about_page_url=None,
        about_content=None,
        contact_page_url=None,
        contact_content=None,
        goals_page_url=None,
        goals_content=None,
    )

    with TestingSessionLocal() as db:
        website = Website(
            website_url=data.website_url,
            domain="example.com",
            category="news_editorial",
        )
        db.add(website)
        db.commit()

        updated = _persist_crawl(data, db)
        updated_website = db.scalar(
            select(Website).where(Website.website_url == data.website_url)
        )

    assert updated_website is not None
    assert updated_website.category == "news_editorial"
