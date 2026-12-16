from fastapi.testclient import TestClient


def test_personal_account_api_requires_no_app_password(monkeypatch, tmp_path):
    from app import database, main
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "api.sqlite3")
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
