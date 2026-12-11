from app.services.normalization import extract_tld


def test_extract_tld_uses_public_suffix():
    assert extract_tld("https://shop.example.co.uk") == "co.uk"
    assert extract_tld("https://example.com") == "com"
    assert extract_tld("http://localhost") == ""
