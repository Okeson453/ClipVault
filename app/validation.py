from urllib.parse import urlparse

ALLOWED_HOSTS = {"tiktok.com", "www.tiktok.com", "m.tiktok.com", "vm.tiktok.com", "vt.tiktok.com"}

def validate_tiktok_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048:
        raise ValueError("Enter a valid TikTok URL.")
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or host not in ALLOWED_HOSTS:
        raise ValueError("Only TikTok video URLs are supported.")
    if parsed.username or parsed.password or not parsed.path:
        raise ValueError("The TikTok URL is malformed.")
    short_hosts = {"vm.tiktok.com", "vt.tiktok.com"}
    if host not in short_hosts and not __import__("re").search(r"/@[^/]+/video/\d+", parsed.path):
        raise ValueError("Paste a direct TikTok video URL containing /video/. Profile and collection URLs are not supported.")
    return url.strip()


def client_ip(headers, peer: str | None, trusted_header: str) -> str:
    """Address used for login throttling. Only a configured edge header is trusted."""
    value = (headers.get(trusted_header) or "").strip() if trusted_header else ""
    return value or peer or "unknown"
