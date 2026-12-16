import sqlite3
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Any
from .config import DB_PATH, MAX_JOB_ATTEMPTS, RETRY_BASE_SECONDS, SESSION_SECRET


UNCONFIRMED_MESSAGE = "Upload outcome unknown: this video may already be on YouTube. Check YouTube Studio before uploading again."


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect():
    conn = sqlite3.connect(str(DB_PATH), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _backup_before_migration():
    """Create a one-time SQLite-consistent backup before schema migration."""
    path = Path(DB_PATH)
    if not path.exists() or path.stat().st_size == 0:
        return None
    backup = path.with_name(path.name + ".pre-multi-account.bak")
    if backup.exists():
        return backup
    source = sqlite3.connect(str(path))
    target = sqlite3.connect(str(backup))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()
    return backup


def _token_cipher():
    from cryptography.fernet import Fernet
    import base64
    key = base64.urlsafe_b64encode(hashlib.sha256((SESSION_SECRET + ":clipvault-google-token-v1").encode()).digest())
    return Fernet(key)


def encrypt_token(token: str | None) -> str | None:
    if token is None:
        return None
    return _token_cipher().encrypt(token.encode()).decode()


def decrypt_token(token: str | None) -> str | None:
    if token is None:
        return None
    return _token_cipher().decrypt(token.encode()).decode()


def create_or_get_account(email: str, status: str = "active") -> dict:
    email = email.strip().lower()
    if not email or "@" not in email:
        raise ValueError("A valid email address is required.")
    if status not in {"active", "disabled", "disconnected"}:
        raise ValueError("Invalid account status.")
    stamp = now_iso()
    with connect() as db:
        db.execute("INSERT INTO accounts(id,email,status,created_at,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(email) DO NOTHING",
                   (str(uuid.uuid4()), email, status, stamp, stamp))
        row = db.execute("SELECT * FROM accounts WHERE email=?", (email,)).fetchone()
    return dict(row)


def get_account(account_id: str) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    return dict(row) if row else None


def get_account_by_email(email: str) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT * FROM accounts WHERE email=?", (email.strip().lower(),)).fetchone()
    return dict(row) if row else None


def update_account(account_id: str, *, email: str | None = None, status: str | None = None) -> dict | None:
    values = {}
    if email is not None:
        normalized = email.strip().lower()
        if not normalized or "@" not in normalized:
            raise ValueError("A valid email address is required.")
        values["email"] = normalized
    if status is not None:
        if status not in {"active", "disabled", "disconnected"}:
            raise ValueError("Invalid account status.")
        values["status"] = status
    if values:
        values["updated_at"] = now_iso()
        with connect() as db:
            db.execute("UPDATE accounts SET " + ",".join(f"{k}=?" for k in values) + " WHERE id=?", (*values.values(), account_id))
    return get_account(account_id)


def list_accounts() -> list[dict]:
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM accounts ORDER BY created_at,id").fetchall()]


def save_google_account(account_id: str, *, google_email: str | None, access_token: str | None,
                        refresh_token: str | None, token_expiry: str | None, service: str = "combined",
                        drive_folder_id: str | None = None, youtube_channel_id: str | None = None):
    if service not in {"drive", "youtube", "combined"}:
        raise ValueError("Invalid Google service.")
    stamp = now_iso()
    with connect() as db:
        if not db.execute("SELECT 1 FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise ValueError("Account does not exist.")
        db.execute("""INSERT INTO google_accounts(id,account_id,service,google_email,encrypted_access_token,encrypted_refresh_token,token_expiry,drive_folder_id,youtube_channel_id,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(account_id,service) DO UPDATE SET google_email=excluded.google_email,
            encrypted_access_token=excluded.encrypted_access_token,
            encrypted_refresh_token=COALESCE(excluded.encrypted_refresh_token,google_accounts.encrypted_refresh_token),
            token_expiry=excluded.token_expiry,drive_folder_id=COALESCE(excluded.drive_folder_id,google_accounts.drive_folder_id),
            youtube_channel_id=COALESCE(excluded.youtube_channel_id,google_accounts.youtube_channel_id),updated_at=excluded.updated_at""",
            (str(uuid.uuid4()), account_id, service, google_email, encrypt_token(access_token), encrypt_token(refresh_token), token_expiry, drive_folder_id, youtube_channel_id, stamp, stamp))


def get_google_account(account_id: str, *, service: str = "combined", include_tokens: bool = False) -> dict | None:
    with connect() as db:
        row = db.execute("SELECT * FROM google_accounts WHERE account_id=? AND service=?", (account_id, service)).fetchone()
    if not row:
        return None
    result = dict(row)
    if include_tokens:
        result["access_token"] = decrypt_token(result.pop("encrypted_access_token"))
        result["refresh_token"] = decrypt_token(result.pop("encrypted_refresh_token"))
    else:
        result.pop("encrypted_access_token", None)
        result.pop("encrypted_refresh_token", None)
    return result


def disconnect_google_account(account_id: str) -> bool:
    with connect() as db:
        changed = db.execute("DELETE FROM google_accounts WHERE account_id=?", (account_id,)).rowcount
        if changed:
            db.execute("UPDATE accounts SET status='disconnected',updated_at=? WHERE id=?", (now_iso(), account_id))
    return bool(changed)


def set_account_settings(account_id: str, settings: dict) -> dict:
    stamp = now_iso()
    encoded = json.dumps(settings, separators=(",", ":"), sort_keys=True)
    with connect() as db:
        if not db.execute("SELECT 1 FROM accounts WHERE id=?", (account_id,)).fetchone():
            raise ValueError("Account does not exist.")
        db.execute("""INSERT INTO account_settings(id,account_id,settings,created_at,updated_at) VALUES(?,?,?,?,?)
            ON CONFLICT(account_id) DO UPDATE SET settings=excluded.settings,updated_at=excluded.updated_at""",
            (str(uuid.uuid4()), account_id, encoded, stamp, stamp))
        row = db.execute("SELECT * FROM account_settings WHERE account_id=?", (account_id,)).fetchone()
    out = dict(row); out["settings"] = json.loads(out["settings"]); return out


def get_account_settings(account_id: str) -> dict:
    with connect() as db:
        row = db.execute("SELECT settings FROM account_settings WHERE account_id=?", (account_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def rollback_migration(backup_path: str | None = None):
    """Restore the pre-migration backup; caller must stop application writers first."""
    source = Path(backup_path) if backup_path else Path(str(DB_PATH) + ".pre-multi-account.bak")
    if not source.exists():
        raise FileNotFoundError("Pre-migration database backup not found.")
    shutil.copy2(source, DB_PATH)


def init_db():
    _backup_before_migration()
    with connect() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""CREATE TABLE IF NOT EXISTS accounts (
            id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled','disconnected')),
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS google_accounts (
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            service TEXT NOT NULL DEFAULT 'combined', google_email TEXT, encrypted_access_token TEXT, encrypted_refresh_token TEXT, token_expiry TEXT,
            drive_folder_id TEXT, youtube_channel_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS account_settings (
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL UNIQUE REFERENCES accounts(id) ON DELETE CASCADE,
            settings TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id) ON DELETE RESTRICT, url TEXT NOT NULL, status TEXT NOT NULL,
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
        if "account_id" not in columns:
            db.execute("ALTER TABLE jobs ADD COLUMN account_id TEXT REFERENCES accounts(id) ON DELETE RESTRICT")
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
        stamp = now_iso()
        legacy_email = "legacy@clipvault.local"
        db.execute("INSERT INTO accounts(id,email,status,created_at,updated_at) VALUES('legacy',?,'active',?,?) ON CONFLICT(id) DO NOTHING", (legacy_email, stamp, stamp))
        db.execute("UPDATE jobs SET account_id='legacy' WHERE account_id IS NULL")
        db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_account_created ON jobs(account_id,created_at DESC)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_google_accounts_account_service ON google_accounts(account_id,service)")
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


def create_job(job_id: str, url: str, custom_title=None, custom_description=None, custom_tags=None, privacy_status="public", publish_mode="immediate", account_id: str = "legacy"):
    stamp = now_iso()
    with connect() as db:
        db.execute("INSERT INTO jobs(id,account_id,url,status,stage,progress,attempts,max_attempts,next_attempt_at,created_at,updated_at,custom_title,custom_description,custom_tags,privacy_status,publish_mode,publish_approved) VALUES(?,?,?,'queued','queued',0,0,?,?,?,?,?,?,?,?,?,0)",
                   (job_id, account_id, url, MAX_JOB_ATTEMPTS, stamp, stamp, stamp, custom_title, custom_description, custom_tags, privacy_status, publish_mode))


def update_job(job_id: str, *, account_id: str | None = None, **fields: Any):
    allowed = {"status", "stage", "progress", "title", "filename", "file_size", "drive_file_id", "drive_url", "youtube_video_id", "youtube_url", "youtube_progress", "metadata_json", "source_description", "analytics_json", "analytics_updated_at", "custom_title", "custom_description", "custom_tags", "privacy_status", "publish_mode", "publish_approved", "upload_unconfirmed", "error", "attempts", "publish_attempts", "max_publish_attempts", "next_attempt_at"}
    values = {k: v for k, v in fields.items() if k in allowed}
    if not values:
        return
    values["updated_at"] = now_iso()
    assignments = ",".join(f"{key}=?" for key in values)
    with connect() as db:
        db.execute(f"UPDATE jobs SET {assignments} WHERE id=?" + (" AND account_id=?" if account_id else ""), (*values.values(), job_id, *((account_id,) if account_id else ())))


def get_job(job_id: str, account_id: str | None = None):
    with connect() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?" + (" AND account_id=?" if account_id else ""), (job_id, *((account_id,) if account_id else ()))).fetchone()
    return dict(row) if row else None


def list_jobs(limit: int = 30, account_id: str | None = None):
    with connect() as db:
        rows = db.execute("SELECT * FROM jobs" + (" WHERE account_id=?" if account_id else "") + " ORDER BY created_at DESC LIMIT ?", (*((account_id,) if account_id else ()), limit)).fetchall()
    return [dict(row) for row in rows]


def job_totals(account_id: str | None = None):
    with connect() as db:
        row = db.execute("SELECT COUNT(*), COALESCE(SUM(status='pending_upload'),0), COALESCE(SUM(status='completed' AND youtube_video_id IS NOT NULL),0) FROM jobs" + (" WHERE account_id=?" if account_id else ""), ((account_id,) if account_id else ())).fetchone()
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
        row = db.execute("SELECT id,account_id,url,attempts,max_attempts FROM jobs WHERE status='queued' AND drive_file_id IS NULL AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY created_at LIMIT 1", (stamp,)).fetchone()
        if row is None:
            db.commit()
            return None
        changed = db.execute("UPDATE jobs SET status='processing',stage='worker-starting',progress=0,attempts=attempts+1,error=NULL,updated_at=? WHERE id=? AND status='queued'", (stamp, row['id'])).rowcount
        db.commit()
        return {"id": row["id"], "account_id": row["account_id"], "url": row["url"], "attempt": row["attempts"] + 1, "max_attempts": row["max_attempts"]} if changed else None


def fail_or_retry(job_id: str, error: str, attempt: int, max_attempts: int):
    if attempt >= max_attempts:
        update_job(job_id, status="failed", stage="failed", error=error[:1000], progress=0, next_attempt_at=None)
        return
    delay = min(3600, RETRY_BASE_SECONDS * (2 ** max(0, attempt - 1)))
    retry_at = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
    update_job(job_id, status="queued", stage="retry-scheduled", error=f"Attempt {attempt}/{max_attempts} failed: {error}"[:1000], progress=0, next_attempt_at=retry_at)


def retry_job(job_id: str, account_id: str | None = None):
    """Manually retry a failed job from its durable checkpoint where possible."""
    stamp = now_iso()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT drive_file_id,publish_mode,publish_approved FROM jobs WHERE id=? AND status='failed'" + (" AND account_id=?" if account_id else ""), (job_id, *((account_id,) if account_id else ()))).fetchone()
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
        changed = db.execute("UPDATE jobs SET status=?,stage=?,progress=CASE WHEN ? THEN 96 ELSE 0 END,error=NULL,metadata_json=CASE WHEN ? THEN NULL ELSE metadata_json END,attempts=0,publish_attempts=0,upload_unconfirmed=0,next_attempt_at=?,updated_at=? WHERE id=? AND status='failed'" + (" AND account_id=?" if account_id else ""), (status, stage, int(has_drive), int(has_drive), stamp, stamp, job_id, *((account_id,) if account_id else ()))).rowcount
        db.commit()
    return bool(changed)


def approve_publish(job_id: str, account_id: str | None = None):
    """Release a Drive-verified job from manual review into the publish queue."""
    stamp = now_iso()
    with connect() as db:
        changed = db.execute("UPDATE jobs SET status='pending_upload',stage='pending-upload-slot',publish_approved=1,error=NULL,next_attempt_at=?,updated_at=? WHERE id=? AND status='awaiting_approval' AND drive_file_id IS NOT NULL" + (" AND account_id=?" if account_id else ""), (stamp, stamp, job_id, *((account_id,) if account_id else ()))).rowcount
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
        job = db.execute("SELECT id,account_id FROM jobs WHERE status='pending_upload' AND drive_file_id IS NOT NULL AND (next_attempt_at IS NULL OR next_attempt_at<=?) ORDER BY created_at LIMIT 1", (stamp,)).fetchone()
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
