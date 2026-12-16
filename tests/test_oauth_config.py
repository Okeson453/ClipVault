import json

from app import drive


def test_oauth_from_client_secret_json_env(monkeypatch, tmp_path):
    monkeypatch.setattr(drive, "CLIENT_SECRET_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(
        drive,
        "GOOGLE_CLIENT_SECRET_JSON",
        json.dumps(
            {
                "web": {
                    "client_id": "test-client-id.apps.googleusercontent.com",
                    "client_secret": "test-secret",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                    "redirect_uris": ["https://example.up.railway.app/auth/google/callback"],
                }
            }
        ),
    )
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET", "")
    monkeypatch.setattr(drive, "PUBLIC_BASE_URL", "https://example.up.railway.app")

    assert drive.oauth_configured() is True
    flow = drive.create_oauth_flow()
    assert flow.client_config["client_id"] == "test-client-id.apps.googleusercontent.com"
    assert flow.redirect_uri == "https://example.up.railway.app/auth/google/callback"


def test_oauth_from_id_and_secret_env(monkeypatch, tmp_path):
    monkeypatch.setattr(drive, "CLIENT_SECRET_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET_JSON", "")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_ID", "id-from-env.apps.googleusercontent.com")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET", "secret-from-env")
    monkeypatch.setattr(drive, "PUBLIC_BASE_URL", "https://example.up.railway.app")

    assert drive.oauth_configured() is True
    flow = drive.create_oauth_flow()
    assert flow.client_config["client_id"] == "id-from-env.apps.googleusercontent.com"
    assert flow.redirect_uri == "https://example.up.railway.app/auth/google/callback"


def test_drive_and_youtube_oauth_use_disjoint_scope_requests(monkeypatch, tmp_path):
    monkeypatch.setattr(drive, "CLIENT_SECRET_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(
        drive,
        "GOOGLE_CLIENT_SECRET_JSON",
        json.dumps({"web": {"client_id": "test.apps.googleusercontent.com", "client_secret": "secret", "auth_uri": "https://accounts.google.com/o/oauth2/auth", "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["https://example.up.railway.app/auth/google/callback"]}}),
    )
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET", "")

    drive_flow = drive.create_oauth_flow(service="drive")
    youtube_flow = drive.create_oauth_flow(service="youtube")
    assert set(drive_flow.oauth2session.scope) == {"openid", "email", "https://www.googleapis.com/auth/drive.file"}
    assert set(youtube_flow.oauth2session.scope) == {"openid", "email", "https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/yt-analytics.readonly"}
    assert (set(drive_flow.oauth2session.scope) - {"openid", "email"}).isdisjoint(set(youtube_flow.oauth2session.scope) - {"openid", "email"})


def test_oauth_invalid_json_reports_unconfigured(monkeypatch, tmp_path):
    monkeypatch.setattr(drive, "CLIENT_SECRET_FILE", tmp_path / "missing.json")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET_JSON", "{not-json")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_ID", "")
    monkeypatch.setattr(drive, "GOOGLE_CLIENT_SECRET", "")

    assert drive.oauth_configured() is False
