from app import database


def test_durable_queue_claim_and_retry(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("job-1", "https://www.tiktok.com/@creator/video/123")
    claimed = database.claim_next_job()
    assert claimed["id"] == "job-1"
    assert claimed["attempt"] == 1
    assert database.get_job("job-1")["status"] == "processing"
    database.fail_or_retry("job-1", "temporary network error", 1, 4)
    job = database.get_job("job-1")
    assert job["status"] == "queued"
    assert job["next_attempt_at"] is not None


def test_terminal_failure_can_be_requeued(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("job-2", "https://www.tiktok.com/@creator/video/456")
    database.update_job("job-2", status="failed", stage="failed", error="permanent")
    assert database.retry_job("job-2") is True
    assert database.get_job("job-2")["status"] == "queued"


def test_v23_schema_has_youtube_checkpoint_fields(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("job-yt", "https://www.tiktok.com/@creator/video/789")
    database.update_job("job-yt", drive_file_id="drive-1", drive_url="https://drive.google.com/file/d/drive-1/view",
                        youtube_video_id="youtube-1", youtube_url="https://www.youtube.com/watch?v=youtube-1",
                        youtube_progress=100, metadata_json='{}')
    job = database.get_job("job-yt")
    assert job["drive_file_id"] == "drive-1"
    assert job["youtube_video_id"] == "youtube-1"
    assert job["youtube_progress"] == 100


def test_review_job_waits_for_explicit_publish_approval(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("review-1", "https://www.tiktok.com/@creator/video/321", publish_mode="review")
    job = database.get_job("review-1")
    assert job["publish_mode"] == "review"
    assert job["publish_approved"] == 0
    assert database.approve_publish("review-1") is False
    database.update_job("review-1", status="awaiting_approval", drive_file_id="drive-file-1")
    assert database.approve_publish("review-1") is True
    approved = database.get_job("review-1")
    assert approved["status"] == "pending_upload"
    assert approved["publish_approved"] == 1


def test_global_publish_scheduler_enforces_interval(monkeypatch, tmp_path):
    from datetime import datetime, timezone, timedelta
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    for jid in ("scheduled-1", "scheduled-2"):
        database.create_job(jid, f"https://www.tiktok.com/@creator/video/{jid}")
        database.update_job(jid, drive_file_id=f"drive-{jid}", status="pending_upload")
    first = database.claim_next_publish_job(3 * 3600)
    assert first["id"] == "scheduled-1"
    # A claimed/failed attempt does not consume a successful-publish cadence slot.
    database.fail_publish("scheduled-1", "temporary network failure")
    second = database.claim_next_publish_job(3 * 3600)
    assert second["id"] == "scheduled-2"
    database.mark_publish_completed()
    assert database.claim_next_publish_job(3 * 3600) is None


def test_publish_failures_are_capped(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("publish-fail", "https://www.tiktok.com/@creator/video/fail")
    database.update_job("publish-fail", drive_file_id="drive-fail", status="publishing", publish_attempts=4)
    database.fail_publish("publish-fail", "permission denied")
    assert database.get_job("publish-fail")["status"] == "failed"


def test_review_gate_survives_database_reinitialization(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("review-recovery", "https://www.tiktok.com/@creator/video/review", publish_mode="review")
    database.update_job("review-recovery", drive_file_id="drive-review", status="queued")
    database.init_db()
    recovered = database.get_job("review-recovery")
    assert recovered["status"] == "awaiting_approval"
    assert recovered["publish_approved"] == 0


def test_analytics_fields_persist(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("analytics-1", "https://www.tiktok.com/@creator/video/999")
    database.update_job("analytics-1", youtube_video_id="video-1", analytics_json='{"views":123}', analytics_updated_at="2026-12-11T00:00:00+00:00")
    job = database.get_job("analytics-1")
    assert job["analytics_json"] == '{"views":123}'
    assert job["analytics_updated_at"]


def test_global_publish_pause_does_not_consume_job_attempts(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    for jid in ("global-a", "global-b"):
        database.create_job(jid, f"https://www.tiktok.com/@creator/video/{jid}")
        database.update_job(jid, drive_file_id=f"drive-{jid}", status="pending_upload")
    claimed = database.claim_next_publish_job(3 * 3600)
    assert claimed["id"] == "global-a"
    database.fail_publish("global-a", "quotaExceeded", global_pause_seconds=3600)
    assert database.get_job("global-a")["status"] == "pending_upload"
    assert database.get_job("global-a")["publish_attempts"] == 0
    assert database.claim_next_publish_job(3 * 3600) is None


def test_manual_retry_of_publish_failed_job_uses_drive_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("retry-publish", "https://www.tiktok.com/@creator/video/retry")
    database.update_job("retry-publish", drive_file_id="drive-existing", status="failed", publish_attempts=4)
    assert database.retry_job("retry-publish") is True
    job = database.get_job("retry-publish")
    assert job["status"] == "pending_upload"
    assert job["publish_attempts"] == 0
    assert job["drive_file_id"] == "drive-existing"


def test_manual_retry_preserves_unapproved_review_gate(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("retry-review", "https://www.tiktok.com/@creator/video/review", publish_mode="review")
    database.update_job("retry-review", drive_file_id="drive-review", status="failed", publish_attempts=4)
    assert database.retry_job("retry-review") is True
    job = database.get_job("retry-review")
    assert job["status"] == "awaiting_approval"
    assert job["publish_approved"] == 0


def test_pause_reason_is_exposed_and_cleared_after_expiry(monkeypatch, tmp_path):
    from datetime import datetime, timezone, timedelta
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("pause-job", "https://www.tiktok.com/@creator/video/999")
    database.update_job("pause-job", status="publishing", drive_file_id="drive-1", publish_attempts=1)
    database.fail_publish("pause-job", "quota", global_pause_seconds=600, pause_reason="Daily quota exhausted")
    status = database.publish_slot_status(10800)
    assert status["publishing_paused"] is True
    assert status["pause_reason"] == "Daily quota exhausted"
    with database.connect() as db:
        expired = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        db.execute("UPDATE scheduler_state SET value=? WHERE key='publish_pause_until'", (expired,))
    database.claim_next_publish_job(10800)
    status = database.publish_slot_status(10800)
    assert status["publishing_paused"] is False
    assert status["pause_reason"] is None


def test_manual_retry_clears_cached_metadata_for_drive_checkpoint(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("retry-metadata", "https://www.tiktok.com/@creator/video/123")
    database.update_job("retry-metadata", drive_file_id="drive-existing", status="failed", metadata_json='{"snippet":{"title":"bad < title"}}')
    assert database.retry_job("retry-metadata") is True
    assert database.get_job("retry-metadata")["metadata_json"] is None


def test_manual_google_reconnect_pause_holds_queue_until_cleared(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "jobs.sqlite3")
    database.init_db()
    database.create_job("oauth-pause", "https://www.tiktok.com/@creator/video/555")
    database.update_job("oauth-pause", drive_file_id="drive-oauth", status="publishing", publish_attempts=1)
    database.fail_publish("oauth-pause", "Google authorization expired", manual_pause=True,
                          pause_reason="Reconnect Google to resume publishing")
    assert database.get_job("oauth-pause")["status"] == "pending_upload"
    assert database.get_job("oauth-pause")["publish_attempts"] == 0
    status = database.publish_slot_status(10800)
    assert status["publishing_paused"] is True
    assert status["pause_until"] is None
    assert database.claim_next_publish_job(10800) is None
    database.clear_publish_pause()
    assert database.publish_slot_status(10800)["publishing_paused"] is False
