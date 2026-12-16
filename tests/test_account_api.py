from fastapi.testclient import TestClient


def test_google_oauth_callback_uses_verified_email_for_account(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "oauth-api.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "")

    class FakeCredentials:
        pass

    class FakeFlow:
        code_verifier = "pkce-verifier"
        credentials = FakeCredentials()

        def authorization_url(self, **kwargs):
            return "https://accounts.google.test/authorize", "oauth-state"

        def fetch_token(self, code):
            assert code == "oauth-code"

    flow = FakeFlow()
    monkeypatch.setattr(main.drive, "create_oauth_flow", lambda **kwargs: flow)
    monkeypatch.setattr(main.drive, "get_google_identity_email", lambda creds: "person@example.com")
    saved = {}

    def save_credentials(creds, *, service, account_id, google_email):
        saved.update(service=service, account_id=account_id, google_email=google_email)

    monkeypatch.setattr(main.drive, "save_credentials", save_credentials)
    monkeypatch.setattr(main.drive, "drive_status", lambda account_id: {"connected": False})

    with TestClient(main.app) as client:
        selected = client.post("/api/accounts", json={"email": "someone-else@example.com"}).json()
        started = client.get(f"/auth/google/drive/start?account_id={selected['id']}", follow_redirects=False)
        assert started.status_code == 307
        callback = client.get("/auth/google/callback?state=oauth-state&code=oauth-code", follow_redirects=False)
        assert callback.status_code == 307
        google_account = database.get_account_by_email("person@example.com")
        assert google_account is not None
        assert google_account["id"] != selected["id"]
        assert callback.headers["location"].endswith(f"account_id={google_account['id']}")
        assert saved == {"service": "drive", "account_id": google_account["id"], "google_email": "person@example.com"}


def test_account_api_and_idempotency(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "")
    with TestClient(main.app) as client:
        config = client.get("/api/config")
        assert config.status_code == 200
        assert config.json()["auth_required"] is False
        one = client.post("/api/accounts", json={"email": "one@example.com"}).json()
        same = client.post("/api/accounts", json={"email": "ONE@example.com"}).json()
        two = client.post("/api/accounts", json={"email": "two@example.com"}).json()
        assert one["id"] == same["id"]
        assert one["id"] != two["id"]
        assert client.get(f"/api/downloads?account_id={one['id']}").json()["jobs"] == []
        hidden_job = client.get(f"/api/downloads/not-a-job?account_id={one['id']}")
        assert hidden_job.status_code == 404
        settings = client.put(f"/api/accounts/{one['id']}/settings", json={"settings": {"theme": "dark"}})
        assert settings.json()["settings"] == {"theme": "dark"}


def test_shared_password_is_access_gate_not_account_identity(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "password-api.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "one-shared-password")
    with TestClient(main.app) as client:
        config = client.get("/api/config")
        assert config.json() == {"auth_required": True, "authenticated": False}
        assert client.get("/api/accounts").status_code == 401
        login = client.post("/api/login", json={"password": "one-shared-password"})
        assert login.status_code == 200
        assert client.get("/api/accounts").status_code == 200
