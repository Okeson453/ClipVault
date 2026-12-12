import pytest
from app.validation import validate_tiktok_url


def test_accepts_tiktok_video_url():
    assert validate_tiktok_url("https://www.tiktok.com/@creator/video/123456") .startswith("https://")


@pytest.mark.parametrize("url", [
    "https://example.com/video/1",
    "http://127.0.0.1/admin",
    "file:///etc/passwd",
    "https://tiktok.com.evil.example/video/1",
])
def test_rejects_non_tiktok_urls(url):
    with pytest.raises(ValueError):
        validate_tiktok_url(url)


def test_rejects_profile_url():
    with pytest.raises(ValueError):
        validate_tiktok_url("https://www.tiktok.com/@someuser")


def test_accepts_short_video_link():
    assert validate_tiktok_url("https://vm.tiktok.com/ZM123456/").startswith("https://")
