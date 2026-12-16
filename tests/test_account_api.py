from fastapi.testclient import TestClient


def _mock_oauth(monkeypatch, main, saved):
    class FakeCredentials:
        email = None

    class FakeFlow:
        def __init__(self):
            self.code_verifier = "pkce-verifier"
            self.credentials = FakeCredentials()

        def authorization_url(self, **kwargs):
            return "https://accounts.google.test/authorize", "oauth-state"

        def fetch_token(self, code):
            self.credentials.email = code

    monkeypatch.setattr(main.drive, "create_oauth_flow", lambda **kwargs: FakeFlow())
    monkeypatch.setattr(main.drive, "get_google_identity_email", lambda creds: creds.email)

    def save_credentials(creds, *, service, account_id, google_email):
        saved.append({"service": service, "account_id": account_id, "google_email": google_email})

    monkeypatch.setattr(main.drive, "save_credentials", save_credentials)
    monkeypatch.setattr(main.drive, "drive_status", lambda account_id: {"connected": False})


def _connect_google(client, email):
    started = client.get("/auth/google/drive/start", follow_redirects=False)
    assert started.status_code == 307
    callback = client.get(f"/auth/google/callback?state=oauth-state&code={email}", follow_redirects=False)
    assert callback.status_code == 307
    assert f"account_id=" in callback.headers["location"]
    return callback


def test_google_oauth_callback_uses_verified_email_for_account(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "oauth-api.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "")
    saved = []
    _mock_oauth(monkeypatch, main, saved)

    with TestClient(main.app) as client:
        response = _connect_google(client, "person@example.com")
        google_account = database.get_account_by_email("person@example.com")
        assert google_account is not None
        assert response.headers["location"].endswith(f"account_id={google_account['id']}")
        assert saved == [{"service": "drive", "account_id": google_account["id"], "google_email": "person@example.com"}]
        assert client.get("/api/accounts").json()["accounts"] == [google_account]


def test_shared_password_sessions_are_isolated_by_verified_google_identity(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "isolation.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "one-shared-password")
    saved = []
    _mock_oauth(monkeypatch, main, saved)

    with TestClient(main.app) as person_one, TestClient(main.app) as person_two:
        for client in (person_one, person_two):
            before_login = client.get("/api/config")
            assert before_login.status_code == 200
            assert before_login.json()["authenticated"] is False
            assert client.get("/api/accounts").status_code == 401
            assert client.post("/api/login", json={"password": "one-shared-password"}).status_code == 200
            setup = client.get("/api/config").json()
            assert setup["identity_required"] is True
            assert setup["account"] is None
            assert client.get("/api/accounts").json() == {"accounts": []}

        _connect_google(person_one, "one@example.com")
        _connect_google(person_two, "two@example.com")
        one = database.get_account_by_email("one@example.com")
        two = database.get_account_by_email("two@example.com")
        assert one["id"] != two["id"]

        assert [a["id"] for a in person_one.get("/api/accounts").json()["accounts"]] == [one["id"]]
        assert [a["id"] for a in person_two.get("/api/accounts").json()["accounts"]] == [two["id"]]
        assert person_one.get(f"/api/config?account_id={two['id']}").json()["account"]["id"] == one["id"]
        assert person_one.get(f"/api/downloads?account_id={two['id']}").status_code == 404
        assert person_one.get(f"/auth/google/youtube/start?account_id={two['id']}").status_code == 404
        assert person_one.get(f"/api/accounts/{two['id']}/settings").status_code == 404
        assert person_one.put(f"/api/accounts/{two['id']}/settings", json={"settings": {"theme": "dark"}}).status_code == 404
        assert person_one.post("/api/accounts", json={"email": "third@example.com"}).status_code == 403

        database.create_job("one-job", "https://www.tiktok.com/@user/video/123", "One", None, None, "public", "immediate", account_id=one["id"])
        database.create_job("two-job", "https://www.tiktok.com/@user/video/456", "Two", None, None, "public", "immediate", account_id=two["id"])
        database.update_job("one-job", status="pending_upload", account_id=one["id"])
        database.update_job("two-job", status="pending_upload", account_id=two["id"])
        one_jobs = person_one.get("/api/downloads").json()
        two_jobs = person_two.get("/api/downloads").json()
        assert [job["id"] for job in one_jobs["jobs"]] == ["one-job"]
        assert [job["id"] for job in two_jobs["jobs"]] == ["two-job"]
        assert one_jobs["publish_slot"]["pending_count"] == 1
        assert two_jobs["publish_slot"]["pending_count"] == 1
        assert saved[0]["google_email"] == "one@example.com"
        assert saved[1]["google_email"] == "two@example.com"
        assert person_one.post("/api/logout").json() == {"ok": True}
        assert person_one.get("/api/accounts").status_code == 401


def test_shared_password_remains_gate_but_does_not_establish_account_identity(monkeypatch, tmp_path):
    from app import database, main

    monkeypatch.setattr(database, "DB_PATH", tmp_path / "password-api.sqlite3")
    monkeypatch.setattr(main, "APP_PASSWORD", "one-shared-password")
    with TestClient(main.app) as client:
        config = client.get("/api/config")
        assert config.json() == {"auth_required": True, "authenticated": False}
        assert client.get("/api/accounts").status_code == 401
        assert client.post("/api/login", json={"password": "one-shared-password"}).status_code == 200
        assert client.get("/api/accounts").json() == {"accounts": []}
        assert client.get("/api/downloads").status_code == 428
