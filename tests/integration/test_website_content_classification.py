from app.master_models import MasterWebsite
from app.models import Website
from conftest import TestingMasterSessionLocal, TestingSessionLocal


def test_content_rating_and_tags_update_syncs_to_master_and_is_manual(client):
    with TestingSessionLocal() as db:
        website = Website(
            website_url="https://content-label.example/",
            domain="content-label.example",
        )
        db.add(website)
        db.commit()
        website_id = website.id
        master_website_id = website.master_website_id

    response = client.patch(
        f"/api/v1/websites/{website_id}",
        json={
            "content_rating": "18_PLUS",
            "content_tags": ["nudity", "explicit_sexual_content", "nudity"],
        },
    )

    assert response.status_code == 200
    assert response.json()["content_rating"] == "18_PLUS"
    assert response.json()["content_tags"] == [
        "nudity",
        "explicit_sexual_content",
    ]
    assert response.json()["content_classification_manual"] is True

    with TestingSessionLocal() as db:
        saved = db.get(Website, website_id)
        assert saved is not None
        assert saved.content_classification_manual is True
        assert saved.content_tags == ["nudity", "explicit_sexual_content"]
    with TestingMasterSessionLocal() as db:
        shared = db.get(MasterWebsite, master_website_id)
        assert shared is not None
        assert shared.content_rating == "18_PLUS"
        assert shared.content_tags == ["nudity", "explicit_sexual_content"]
        assert shared.content_classification_manual is True


def test_registry_filters_content_rating_and_tags(client):
    with TestingSessionLocal() as db:
        adult = Website(
            website_url="https://adult-content.example/",
            domain="adult-content.example",
            content_rating="18_PLUS",
            content_tags=["nudity", "explicit_sexual_content"],
        )
        teen = Website(
            website_url="https://teen-content.example/",
            domain="teen-content.example",
            content_rating="13_PLUS",
            content_tags=["violence"],
        )
        db.add_all([adult, teen])
        db.commit()
        adult_id = str(adult.id)

    response = client.get(
        "/api/v1/websites/registry-page",
        params=[
            ("content_rating", "18_PLUS"),
            ("content_tags", "nudity"),
            ("include_counts", "false"),
        ],
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["id"] for item in items] == [adult_id]
