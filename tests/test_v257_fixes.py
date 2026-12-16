import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from app import database, downloader, watermark, youtube
from app.validation import client_ip


@pytest.fixture
def db(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(downloader, "DOWNLOAD_DIR", tmp_path)
    database.init_db()
    database.create_job("j", "https://www.tiktok.com/@a/video/1")
    database.update_job("j", status="publishing", drive_file_id="d", publish_attempts=1)
    return database


def test_reconnect_resumes_paused_job(db):
    db.fail_publish("j", "expired", manual_pause=True)
    assert db.claim_next_publish_job(3600) is None
    db.clear_publish_pause()
    assert db.claim_next_publish_job(3600) == {"id": "j"}


def test_startup_repairs_stranded_job(db):
    db.update_job("j", status="pending_upload", next_attempt_at="manual")
    db.init_db()
    assert db.claim_next_publish_job(3600) == {"id": "j"}


def test_restart_holds_unconfirmed_upload(db):
    db.update_job("j", upload_unconfirmed=1)
    db.init_db()
    assert db.get_job("j")["stage"] == "publish-unconfirmed"
    assert db.claim_next_publish_job(3600) is None
    assert db.retry_job("j") and db.get_job("j")["upload_unconfirmed"] == 0


def test_published_history_survives_pruning(db):
    db.update_job("j", status="completed", youtube_video_id="y")
    db.prune_old_jobs(-1)
    assert db.get_job("j")


class FakeRequest:
    def __init__(self, outcomes):
        self.outcomes, self.resumable_progress, self.resumable_uri = outcomes, 0, None

    def next_chunk(self, num_retries=0):
        self.resumable_uri = "session"
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return None, outcome


def run_upload(monkeypatch, tmp_path, outcomes):
    sessions = []

    class Service:
        def videos(self):
            return self

        def insert(self, **kwargs):
            sessions.append(FakeRequest(outcomes))
            return sessions[-1]

    monkeypatch.setattr("googleapiclient.discovery.build", lambda *a, **k: Service())
    monkeypatch.setattr("app.drive.load_youtube_credentials", lambda: object())
    monkeypatch.setattr(youtube.time, "sleep", lambda s: None)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 10)
    return sessions, lambda: youtube.upload_to_youtube(video, {}, "j")


def test_lost_response_retries_same_session(db, monkeypatch, tmp_path):
    sessions, upload = run_upload(monkeypatch, tmp_path, [ConnectionError(), {"id": "abc"}])
    assert upload()["id"] == "abc"
    assert len(sessions) == 1


def test_exhausted_final_chunk_is_held(db, monkeypatch, tmp_path):
    sessions, upload = run_upload(monkeypatch, tmp_path, [ConnectionError()] * 20)
    with pytest.raises(ConnectionError):
        upload()
    assert len(sessions) == 1
    assert db.get_job("j")["upload_unconfirmed"] == 1


def test_publish_job_does_not_requeue_unconfirmed(db, monkeypatch):
    db.update_job("j", metadata_json="{}")

    def lost(*args):
        db.update_job("j", upload_unconfirmed=1)
        raise ConnectionError("lost")

    monkeypatch.setattr("app.drive.download_drive_file", lambda i, p: p)
    monkeypatch.setattr(downloader, "upload_to_youtube", lost)
    downloader.publish_job({"id": "j"})
    assert db.get_job("j")["status"] == "failed"


@pytest.mark.parametrize("opacity,limit", [(0.14, 80), (0.0, 0)])
def test_opacity_controls_primary_mark(monkeypatch, tmp_path, opacity, limit):
    monkeypatch.setattr(watermark, "WATERMARK_OPACITY", opacity)
    monkeypatch.setattr(watermark, "WATERMARK_TILE_OPACITY", 0.0)
    output = tmp_path / "o.png"
    watermark._render_overlay(720, 1280, output)
    assert Image.open(output).getchannel("A").getextrema()[1] <= limit


def test_client_ip_ignores_untrusted_headers():
    headers = {"x-forwarded-for": "1.1.1.1", "x-real-ip": "2.2.2.2"}
    assert client_ip(headers, "10.0.0.1", "") == "10.0.0.1"
    assert client_ip(headers, "10.0.0.1", "x-real-ip") == "2.2.2.2"


def test_unset_app_env_does_not_require_application_password(tmp_path):
    env = {**os.environ, "APP_ENV": "", "APP_PASSWORD": "", "SESSION_SECRET": "a-session-secret-at-least-32-characters-long", "DATA_DIR": str(tmp_path)}
    del env["APP_ENV"]
    root = Path(__file__).resolve().parent.parent
    if (root / ".env").exists():
        pytest.skip("local .env overrides the environment")
    result = subprocess.run([sys.executable, "-c", "import app.config"], cwd=root, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
