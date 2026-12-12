"""Classification and timing helpers for YouTube publishing failures."""
import http.client
import socket
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo


def seconds_until_pacific_quota_reset(now_utc=None) -> int:
    """Seconds until 00:05 America/Los_Angeles on the next local quota day."""
    now_utc = now_utc or datetime.now(timezone.utc)
    pacific = now_utc.astimezone(ZoneInfo("America/Los_Angeles"))
    next_midnight = (pacific + timedelta(days=1)).replace(hour=0, minute=5, second=0, microsecond=0)
    return max(60, int((next_midnight.astimezone(timezone.utc) - now_utc).total_seconds()))


def classify_publish_failure(exc):
    """Return (permanent, global_pause_seconds, pause_reason)."""
    status = getattr(getattr(exc, "resp", None), "status", None)
    detail = str(getattr(exc, "content", b"") or exc).lower()
    quota_error = any(x in detail for x in ("quotaexceeded", "uploadlimitexceeded", "daily limit exceeded"))
    user_rate_limited = "userratelimitexceeded" in detail or "user rate limit exceeded" in detail
    network_types = (ConnectionError, TimeoutError, socket.timeout, http.client.RemoteDisconnected)
    try:
        import httplib2
        network_types += (httplib2.ServerNotFoundError,)
    except ImportError:
        pass
    network_error = isinstance(exc, network_types)
    permanent = exc.__class__.__name__ == "GoogleReconnectRequired" or status in {400, 401} or (status == 403 and any(x in detail for x in ("insufficientpermissions", "autherror", "invalidcredentials", "accessnotconfigured")))
    if quota_error:
        return permanent, seconds_until_pacific_quota_reset(), "YouTube daily quota exhausted"
    if user_rate_limited:
        return permanent, 600, "YouTube user rate limit; retrying in 10 minutes"
    if network_error:
        return permanent, 600, "Network connection failure; retrying in 10 minutes"
    return permanent, 0, None
