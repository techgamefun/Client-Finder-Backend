import pytest
from pydantic import ValidationError

from app.schemas.website import WebsiteUpdate


def test_website_update_normalizes_and_deduplicates_content_tags():
    update = WebsiteUpdate(
        content_rating="18_PLUS",
        content_tags=["nudity", "nudity", "explicit_sexual_content"],
    )

    assert update.content_rating == "18_PLUS"
    assert update.content_tags == ["nudity", "explicit_sexual_content"]


def test_website_update_rejects_unsupported_content_tags():
    with pytest.raises(ValidationError):
        WebsiteUpdate(content_tags=["unrecognized_tag"])
