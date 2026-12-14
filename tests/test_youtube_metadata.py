from app.youtube import build_metadata


def test_metadata_is_custom_and_public_by_default():
    result = build_metadata("A useful engineering walkthrough", "Source context", "job-123")
    assert result["snippet"]["title"] == "A useful engineering walkthrough"
    assert "Source context" in result["snippet"]["description"]
    assert "ClipVault job:" not in result["snippet"]["description"]
    assert result["snippet"]["tags"]
    assert result["status"]["privacyStatus"] == "public"
    assert result["status"]["selfDeclaredMadeForKids"] is False


def test_user_metadata_and_visibility_override_generated_defaults():
    result = build_metadata(
        "Source title", "Source description", "job-456",
        custom_title="My custom title",
        custom_description="My custom description",
        custom_tags=["alpha", "beta"],
        privacy_status="unlisted",
    )
    assert result["snippet"]["title"] == "My custom title"
    assert result["snippet"]["description"].startswith("My custom description")
    assert "alpha" in result["snippet"]["tags"]
    assert result["status"]["privacyStatus"] == "unlisted"


def test_tiktok_hashtags_and_related_hashtags_reach_youtube_description_and_tags():
    result = build_metadata(
        "Rockefeller Center Christmas Tree",
        "The tree history #TikTokOriginal #ChristmasTree",
        "job-tags",
        custom_description="A rewritten YouTube description.",
        custom_tags=["history"],
        custom_hashtags=["#HolidayHistory", "#ChristmasTree"],
    )
    description = result["snippet"]["description"]
    tags = result["snippet"]["tags"]
    assert "#TikTokOriginal" in description
    assert "#ChristmasTree" in description
    assert "#HolidayHistory" in description
    assert "TikTokOriginal" in tags
    assert "ChristmasTree" in tags
    assert "HolidayHistory" in tags



def test_publish_failure_classification_only_pauses_real_outages():
    from app.publish_errors import classify_publish_failure
    assert classify_publish_failure(RuntimeError("missing credentials"))[1] == 0
    assert classify_publish_failure(FileNotFoundError("video missing"))[1] == 0
    assert classify_publish_failure(TimeoutError("network timeout"))[1] == 600
    assert classify_publish_failure(ConnectionError("connection reset"))[1] == 600
    assert classify_publish_failure(RuntimeError("userRateLimitExceeded"))[1] == 600


def test_pacific_quota_reset_observes_dst():
    from datetime import datetime, timezone, timedelta
    from zoneinfo import ZoneInfo
    from app.publish_errors import seconds_until_pacific_quota_reset
    winter = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
    summer = datetime(2026, 7, 11, 11, 0, tzinfo=timezone.utc)
    winter_target = winter + timedelta(seconds=seconds_until_pacific_quota_reset(winter))
    summer_target = summer + timedelta(seconds=seconds_until_pacific_quota_reset(summer))
    assert winter_target.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%H:%M") == "00:05"
    assert summer_target.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%H:%M") == "00:05"


def test_generated_and_custom_metadata_are_sanitized_and_prefix_applied(monkeypatch):
    import app.youtube as youtube
    monkeypatch.setattr(youtube, "YOUTUBE_TITLE_PREFIX", "[OKESON] ")
    result = build_metadata("Source", "source", "job-x", custom_title="Why <3 this -> trick", custom_description="A <b>great</b> clip")
    assert result["snippet"]["title"].startswith("[OKESON]")
    assert "<" not in result["snippet"]["title"] and ">" not in result["snippet"]["title"]
    assert "<" not in result["snippet"]["description"] and ">" not in result["snippet"]["description"]


def test_google_reconnect_is_a_permanent_job_error():
    from app.publish_errors import classify_publish_failure
    GoogleReconnectRequired = type("GoogleReconnectRequired", (RuntimeError,), {})
    permanent, pause, _ = classify_publish_failure(GoogleReconnectRequired("Reconnect Google"))
    assert permanent is True
    assert pause == 0
