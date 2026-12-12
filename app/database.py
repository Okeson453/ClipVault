import sqlite3
from datetime import datetime, timezone, timedelta
from typing import Any
from .config import DB_PATH, MAX_JOB_ATTEMPTS, RETRY_BASE_SECONDS


UNCONFIRMED_MESSAGE = "Upload outcome unknown: this video may already be on YouTube. Check YouTube Studio before uploading again."


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect():
    conn = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, url TEXT NOT NULL, status TEXT NOT NULL,
            stage TEXT NOT NULL, progress REAL NOT NULL DEFAULT 0,
            title TEXT, filename TEXT, file_size INTEGER, drive_file_id TEXT,
            drive_url TEXT, youtube_video_id TEXT, youtube_url TEXT, youtube_progress REAL NOT NULL DEFAULT 0,
            metadata_json TEXT, source_description TEXT, analytics_json TEXT, analytics_updated_at TEXT, custom_title TEXT, custom_description TEXT, custom_tags TEXT,
            privacy_status TEXT NOT NULL DEFAULT 'public', publish_mode TEXT NOT NULL DEFAULT 'immediate', publish_approved INTEGER NOT NULL DEFAULT 0, error TEXT, attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 4, publish_attempts INTEGER NOT NULL DEFAULT 0, max_publish_attempts INTEGER NOT NULL DEFAULT 4, next_attempt_at TEXT,
            upload_unconfirmed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        columns = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
        additions = {
            "attempts": "INTEGER NOT NULL DEFAULT 0",
            "max_attempts": "INTEGER NOT NULL DEFAULT 4",
            "next_attempt_at": "TEXT",
            "youtube_video_id": "TEXT",
            "youtube_url": "TEXT",
            "youtube_progress": "REAL NOT NULL DEFAULT 0",
            "metadata_json": "TEXT",
            "source_description": "TEXT",
            "custom_title": "TEXT",
            "custom_description": "TEXT",
            "custom_tags": "TEXT",
            "privacy_status": "TEXT NOT NULL DEFAULT 'public'",
            "publish_mode": "TEXT NOT NULL DEFAULT 'immediate'",
            "publish_approved": "INTEGER NOT NULL DEFAULT 0",
            "publish_attempts": "INTEGER NOT NULL DEFAULT 0",
            "max_publish_attempts": "INTEGER NOT NULL DEFAULT 4",
            "upload_unconfirmed": "INTEGER NOT NULL DEFAULT 0",
            "analytics_json": "TEXT",
            "analytics_updated_at": "TEXT",
        }
        for name, declaration in additions.items():
            if name not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {declaration}")
        db.execute("CREATE TABLE IF NOT EXISTS scheduler_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_queue ON jobs(status,next_attempt_at,created_at)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)")
        # A process cannot resume an interrupted yt-dlp/Drive operation. Requeue it
        # durably; the worker removes its partial directory before retrying.
        stamp = now_iso()
        db.execute("""UPDATE jobs SET status=CASE WHEN attempts < max_attempts THEN 'queued' ELSE 'failed' END,
            stage='recovered-after-restart', progress=0,
            error='Worker restarted during processing. The job was recovered for retry.',
            next_attempt_at=?, updated_at=? WHERE status='processing'""", (stamp, stamp))
        # An upload interrupted near completion may already exist on YouTube, so
        # it is held for the operator instead of being sent a second time.
        db.execute("UPDATE jobs SET status='failed',stage='publish-unconfirmed',error=?,next_attempt_at=NULL,updated_at=? WHERE status='publishing' AND upload_unconfirmed=1 AND youtube_video_id IS NULL", (UNCONFIRMED_MESSAGE, stamp))
        db.execute("UPDATE jobs SET status='completed',stage='completed',progress=100,upload_unconfirmed=0,updated_at=? WHERE status='publishing' AND youtube_video_id IS NOT NULL", (stamp,))
        db.execute("UPDATE jobs SET status='pending_upload',stage='recovered-pending-publish',updated_at=? WHERE status='publishing'", (stamp,))
        # Repair jobs stranded by 2.5.6 and earlier after a Google reconnect.
        db.execute("UPDATE jobs SET next_attempt_at=NULL WHERE next_attempt_at='manual'")
        db.execute("UPDATE jobs SET status=CASE WHEN publish_mode='review' AND publish_approved=0 THEN 'awaiting_approval' ELSE 'pending_upload' END,stage=CASE WHEN publish_mode='review' AND publish_approved=0 THEN 'awaiting-approval' ELSE 'pending-upload-slot' END,updated_at=? WHERE status='queued' AND drive_file_id IS NOT NULL AND youtube_video_id IS NULL", (stamp,))


def create_job(job_id: str, url: str, custom_title=None, custom_description=None, custom_tags=None, privacy_status="public", publish_mode="immediate"):
    stamp = now_iso()
    with connect() as db:
        db.execute("INSERT INTO jobs(id,url,status,stage,progress,attempts,max_attempts,next_attempt_at,created_at,updated_at,custom_title,custom_description,custom_tags,privacy_status,publish_mode,publish_approved) VALUES(?,?,'queued','queued',0,0,?,?,?,?,?,?,?,?,?,0)",
                   (job_id, url, MAX_JOB_ATTEMPTS, stamp, stamp, stamp, custom_title, custom_description, custom_tags, privacy_status, publish_mode))


def update_job(job_id: str, **fields: Any):
    allowed = {"status", "stage", "progress", "title", "filename", "file_size", "drive_file_id", "drive_url", "youtube_video_id", "youtube_url", "youtube_progress", "metadata_json", "source_description", "analytics_json", "analytics_updated_at", "custom_title", "custom_description", "custom_tags", "privacy_status", "publish_mode", "publish_approved", "upload_unconfirmed", "error", "attempts", "publish_attempts", "max_publish_attempts", "next_attempt_at"}
    values = {k: v for k, v in fields.items() if k in allowed}
    if not values:
        return
    values["updated_at"] = now_iso()
    assignments = ",".join(f"{key}=?" for key in values)
    with connect() as db:
        db.execute(f"UPDATE jobs SET {assignments} WHERE id=?", (*values.values(), job_id))


def get_job(job_id: str):
    with connect() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs(limit: int = 30):
    with connect() as db:
        rows = db.execute("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [dict(row) for row in rows]


def job_totals():
    with connect() as db:
        row = db.execute("SELECT COUNT(*), COALESCE(SUM(status='pending_upload'),0), COALESCE(SUM(status='completed' AND youtube_video_id IS NOT NULL),0) FROM jobs").fetchone()
    return {"total": row[0], "pending": row[1], "published": row[2]}


def prune_old_jobs(days: int):
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with connect() as db:
        db.execute("DELETE FROM jobs WHERE created_at < ? AND status IN ('completed','failed') AND youtube_video_id IS NULL AND upload_unconfirmed=0", (cutoff,))


def claim_next_job():
    """Single-host SQLite claim; BEGIN IMMEDIATE serializes competing claimers."""
    stamp = now_iso()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT id,url,attempts,max_attempts FROM jobs WHERE status='queued' AND drive_file_id IS NULL AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY created_at LIMIT 1", (stamp,)).fetchone()
        if row is None:
            db.commit()
            return None
        changed = db.execute("UPDATE jobs SET status='processing',stage='worker-starting',progress=0,attempts=attempts+1,error=NULL,updated_at=? WHERE id=? AND status='queued'", (stamp, row['id'])).rowcount
        db.commit()
        return {"id": row["id"], "url": row["url"], "attempt": row["attempts"] + 1, "max_attempts": row["max_attempts"]} if changed else None


def fail_or_retry(job_id: str, error: str, attempt: int, max_attempts: int):
    if attempt >= max_attempts:
        update_job(job_id, status="failed", stage="failed", error=error[:1000], progress=0, next_attempt_at=None)
        return
    delay = min(3600, RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1)))
    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
    update_job(job_id, status="queued", stage="retry-scheduled", error=f"Attempt {attempt}/{max_attempts} failed: {error}"[:1000], progress=0, next_attempt_at=retry_at)


def retry_job(job_id: str):
    """Manually retry a failed job from its durable checkpoint where possible."""
    stamp = now_iso()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT drive_file_id,publish_mode,publish_approved FROM jobs WHERE id=? AND status='failed'", (job_id,)).fetchone()
        if not row:
            db.commit()
            return False
        has_drive = bool(row["drive_file_id"])
        if has_drive and row["publish_mode"] == "review" and not row["publish_approved"]:
            status, stage = "awaiting_approval", "awaiting-approval"
        elif has_drive:
            status, stage = "pending_upload", "pending-upload-slot"
        else:
            status, stage = "queued", "queued"
        changed = db.execute("UPDATE jobs SET status=?,stage=?,progress=CASE WHEN ? THEN 96 ELSE 0 END,error=NULL,metadata_json=CASE WHEN ? THEN NULL ELSE metadata_json END,attempts=0,publish_attempts=0,upload_unconfirmed=0,next_attempt_at=?,updated_at=? WHERE id=? AND status='failed'", (status, stage, int(has_drive), int(has_drive), stamp, stamp, job_id)).rowcount
        db.commit()
    return bool(changed)


def approve_publish(job_id: str):
    """Release a Drive-verified job from manual review into the publish queue."""
    stamp = now_iso()
    with connect() as db:
        changed = db.execute("UPDATE jobs SET status='pending_upload',stage='pending-upload-slot',publish_approved=1,error=NULL,next_attempt_at=?,updated_at=? WHERE id=? AND status='awaiting_approval' AND drive_file_id IS NOT NULL", (stamp, stamp, job_id)).rowcount
    return bool(changed)

def claim_next_publish_job(interval_seconds: int):
    """Atomically reserve a global YouTube publishing slot, at most once per interval."""
    stamp_dt = datetime.now(timezone.utc)
    stamp = stamp_dt.isoformat()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        pause = db.execute("SELECT value FROM scheduler_state WHERE key='publish_pause_until'").fetchone()
        if pause and (pause[0] == "manual" or stamp_dt < datetime.fromisoformat(pause[0])):
            db.commit()
            return None
        if pause:
            db.execute("DELETE FROM scheduler_state WHERE key IN ('publish_pause_until','publish_pause_reason')")
        row = db.execute("SELECT value FROM scheduler_state WHERE key='last_publish_completed_at'").fetchone()
        if row:
            last = datetime.fromisoformat(row[0])
            due = last + timedelta(seconds=interval_seconds)
            if stamp_dt < due:
                db.commit()
                return None
        job = db.execute("SELECT id FROM jobs WHERE status='pending_upload' AND drive_file_id IS NOT NULL AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY created_at LIMIT 1", (stamp,)).fetchone()
        if not job:
            db.commit()
            return None
        changed = db.execute("UPDATE jobs SET status='publishing',stage='youtube-uploading',youtube_progress=0,publish_attempts=publish_attempts+1,updated_at=? WHERE id=? AND status='pending_upload'", (stamp, job['id'])).rowcount
        db.commit()
        return {"id": job['id']} if changed else None


def publish_slot_status(interval_seconds: int):
    with connect() as db:
        row = db.execute("SELECT value FROM scheduler_state WHERE key='last_publish_completed_at'").fetchone()
        pause = db.execute("SELECT value FROM scheduler_state WHERE key='publish_pause_until'").fetchone()
        pause_reason = db.execute("SELECT value FROM scheduler_state WHERE key='publish_pause_reason'").fetchone()
        pending = db.execute("SELECT COUNT(*) FROM jobs WHERE status='pending_upload'").fetchone()[0]
    now = datetime.now(timezone.utc)
    due = datetime.fromisoformat(row[0]) + timedelta(seconds=interval_seconds) if row else now
    manual_pause = bool(pause and pause[0] == "manual")
    if pause and not manual_pause:
        paused_until = datetime.fromisoformat(pause[0])
        if paused_until > due:
            due = paused_until
    remaining = max(0, int((due - now).total_seconds()))
    return {"interval_seconds": interval_seconds, "next_upload_at": due.isoformat() if row or pause else None,
            "seconds_until_next": remaining, "pending_count": pending,
            "publishing_paused": manual_pause or bool(pause and datetime.fromisoformat(pause[0]) > now),
            "pause_until": None if manual_pause else (pause[0] if pause else None),
            "pause_reason": pause_reason[0] if pause_reason else None}


def mark_publish_completed():
    stamp = now_iso()
    with connect() as db:
        db.execute("INSERT INTO scheduler_state(key,value) VALUES('last_publish_completed_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (stamp,))


def fail_publish(job_id: str, error: str, permanent: bool = False, global_pause_seconds: int = 0, pause_reason: str | None = None, manual_pause: bool = False):
    """Handle per-job failures separately from global service/quota outages."""
    current = get_job(job_id) or {}
    attempts = int(current.get("publish_attempts") or 0)
    maximum = int(current.get("max_publish_attempts") or 4)
    if manual_pause or global_pause_seconds > 0:
        now = datetime.now(timezone.utc)
        pause_until = "manual" if manual_pause else (now + timedelta(seconds=global_pause_seconds)).isoformat()
        # The global pause gates claiming; a "manual" job timestamp would never become due.
        retry_at = None if manual_pause else pause_until
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO scheduler_state(key,value) VALUES('publish_pause_until',?) ON CONFLICT(key) DO UPDATE SET value=CASE WHEN value < excluded.value THEN excluded.value ELSE value END", (pause_until,))
            db.execute("INSERT INTO scheduler_state(key,value) VALUES('publish_pause_reason',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (pause_reason or "Publishing temporarily paused",))
            db.execute("UPDATE jobs SET status='pending_upload',stage='global-publish-pause',publish_attempts=MAX(0,publish_attempts-1),error=?,next_attempt_at=?,updated_at=? WHERE id=?", (error[:1000], retry_at, now.isoformat(), job_id))
            db.commit()
        return
    if permanent or attempts >= maximum:
        update_job(job_id, status="failed", stage="publish-failed", error=error[:1000], next_attempt_at=None)
        return
    retry_at = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    update_job(job_id, status="pending_upload", stage="publish-retry-scheduled", error=error[:1000], next_attempt_at=retry_at)



def clear_publish_pause():
    """Clear a global publishing pause after the operator reconnects Google."""
    with connect() as db:
        db.execute("DELETE FROM scheduler_state WHERE key IN ('publish_pause_until','publish_pause_reason')")
        db.execute("UPDATE jobs SET next_attempt_at=NULL WHERE status='pending_upload' AND (stage='global-publish-pause' OR next_attempt_at='manual')")


def cleanup_orphaned_workdirs(download_dir):
    """Remove directories not associated with a live queued/processing job."""
    with connect() as db:
        active = {r[0] for r in db.execute("SELECT id FROM jobs WHERE status IN ('queued','processing')").fetchall()}
    for child in download_dir.iterdir():
        if child.is_dir() and child.name not in active:
            import shutil
            shutil.rmtree(child, ignore_errors=True)
