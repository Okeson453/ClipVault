import asyncio
import os
import logging
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO").upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
import secrets
import uuid
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, field_validator
from starlette.middleware.sessions import SessionMiddleware
from .config import APP_NAME, APP_PASSWORD, SESSION_SECRET, JOB_RETENTION_DAYS, PUBLIC_BASE_URL, DOWNLOAD_DIR, CLIENT_IP_HEADER
from .database import init_db, create_job, get_job, list_jobs, prune_old_jobs, retry_job, approve_publish, cleanup_orphaned_workdirs, publish_slot_status, update_job, job_totals, create_or_get_account, get_account, update_account, set_account_settings, get_account_settings
from .validation import validate_tiktok_url, client_ip
from . import drive
from .worker import run_worker
from .config import DEEPSEEK_API_KEY, DEEPSEEK_MODEL, YOUTUBE_CHUNK_SIZE_MB, YOUTUBE_PUBLISH_INTERVAL_SECONDS

logger = logging.getLogger("clipvault")
_login_failures = defaultdict(deque)

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    prune_old_jobs(JOB_RETENTION_DAYS)
    cleanup_orphaned_workdirs(DOWNLOAD_DIR)
    app.state.worker_stop = asyncio.Event()
    app.state.worker_task = asyncio.create_task(run_worker(app.state.worker_stop), name="clipvault-worker")
    logger.info("ClipVault API and durable worker started")
    try:
        yield
    finally:
        app.state.worker_stop.set()
        try:
            await asyncio.wait_for(app.state.worker_task, timeout=45)
        except asyncio.TimeoutError:
            app.state.worker_task.cancel()
            await asyncio.gather(app.state.worker_task, return_exceptions=True)

app = FastAPI(title=APP_NAME, version="2.5.9", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=SESSION_SECRET, same_site="lax", https_only=PUBLIC_BASE_URL.startswith("https://"), max_age=60 * 60 * 24 * 7)
STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

class DownloadRequest(BaseModel):
    url: str
    title: str | None = None
    description: str | None = None
    tags: str | None = None
    privacy_status: str = "public"
    publish_mode: str = "immediate"
    account_id: str | None = None

    @field_validator("url")
    @classmethod
    def valid_tiktok_url(cls, value):
        return validate_tiktok_url(value)

    @field_validator("title")
    @classmethod
    def valid_title(cls, value):
        if value is not None and (len(value.strip()) == 0 or len(value) > 300):
            raise ValueError("YouTube title must contain 1–300 characters before final YouTube sanitization.")
        return value.strip() if value else None

    @field_validator("description")
    @classmethod
    def valid_description(cls, value):
        if value is not None and len(value.encode("utf-8")) > 5000:
            raise ValueError("YouTube description cannot exceed 5000 bytes.")
        return value


    @field_validator("publish_mode")
    @classmethod
    def valid_publish_mode(cls, value):
        if value not in {"immediate", "review"}:
            raise ValueError("Publish mode must be immediate or review.")
        return value

    @field_validator("privacy_status")
    @classmethod
    def valid_privacy(cls, value):
        if value not in {"public", "unlisted", "private"}:
            raise ValueError("Visibility must be public, unlisted, or private.")
        return value

class LoginRequest(BaseModel):
    password: str

class AccountRequest(BaseModel):
    email: str

class SettingsRequest(BaseModel):
    settings: dict

def require_login(request: Request):
    if APP_PASSWORD and not request.session.get("authenticated"):
        raise HTTPException(status_code=401, detail="Login required.")


def require_account(request: Request, requested_id: str | None = None):
    """Resolve the account bound to this signed browser session; never trust a client-selected owner."""
    require_login(request)
    owner_id = request.session.get("clipvault_account_id")
    if not owner_id:
        raise HTTPException(status_code=428, detail="Connect your Google account to establish your personal ClipVault workspace.")
    if requested_id and requested_id != owner_id:
        # 404 avoids confirming another person's account identifier.
        raise HTTPException(status_code=404, detail="Account not found.")
    account = get_account(owner_id)
    if not account:
        request.session.pop("clipvault_account_id", None)
        request.session.pop("clipvault_google_email", None)
        raise HTTPException(status_code=428, detail="Reconnect your Google account to establish your personal workspace.")
    if account["status"] != "active":
        raise HTTPException(status_code=409, detail="This account is disabled.")
    return account


def account_publish_slot(account_id: str | None = None):
    slot = publish_slot_status(YOUTUBE_PUBLISH_INTERVAL_SECONDS)
    # The upload cadence is shared globally, but pending-job counts are private.
    slot["pending_count"] = job_totals(account_id)["pending"] if account_id else 0
    return slot

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/api/config")
def api_config(request: Request, account_id: str | None = Query(None)):
    authenticated = (not APP_PASSWORD) or bool(request.session.get("authenticated"))
    base = {"auth_required": bool(APP_PASSWORD), "authenticated": authenticated,
            "metadata_ai_configured": bool(DEEPSEEK_API_KEY), "metadata_model": DEEPSEEK_MODEL,
            "youtube_chunk_size_mb": YOUTUBE_CHUNK_SIZE_MB,
            "publish_interval_hours": YOUTUBE_PUBLISH_INTERVAL_SECONDS // 3600}
    if not authenticated:
        return {"auth_required": True, "authenticated": False}
    owner_id = request.session.get("clipvault_account_id")
    if not owner_id:
        # Do not read/display the legacy global integration or another user's account
        # before this session has established a verified Google identity.
        return {**base, "identity_required": True, "account": None,
                "drive": {"configured": drive.oauth_configured(), "connected": False,
                         "folder_configured": False, "youtube_upload_scope": False,
                         "youtube_analytics_scope": False},
                "publish_slot": account_publish_slot()}
    account = require_account(request, owner_id)
    return {**base, "identity_required": False, "account": account,
            "drive": drive.drive_status(owner_id),
            "publish_slot": account_publish_slot(owner_id)}


@app.get("/api/accounts")
def api_accounts(request: Request):
    require_login(request)
    owner_id = request.session.get("clipvault_account_id")
    if not owner_id:
        return {"accounts": []}
    return {"accounts": [require_account(request, owner_id)]}


@app.post("/api/accounts", status_code=403)
def api_create_account(request: Request):
    require_login(request)
    raise HTTPException(status_code=403, detail="ClipVault accounts are created automatically from the verified Google email.")


@app.patch("/api/accounts/{account_id}")
def api_update_account(account_id: str, request: Request, body: AccountRequest | None = None, status: str | None = Query(None)):
    account = require_account(request, account_id)
    if body and body.email.strip().lower() != account["email"].lower():
        raise HTTPException(status_code=409, detail="The account email is its verified Google identity and cannot be edited here.")
    try:
        result = update_account(account_id, status=status)
        if not result:
            raise HTTPException(status_code=404, detail="Account not found.")
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/accounts/{account_id}/settings")
def api_get_settings(account_id: str, request: Request):
    require_account(request, account_id)
    return {"settings": get_account_settings(account_id)}


@app.put("/api/accounts/{account_id}/settings")
def api_put_settings(account_id: str, body: SettingsRequest, request: Request):
    require_account(request, account_id)
    return {"settings": set_account_settings(account_id, body.settings)["settings"]}

@app.post("/api/login")
def login(body: LoginRequest, request: Request):
    if not APP_PASSWORD:
        return {"ok": True}
    ip = client_ip(request.headers, request.client.host if request.client else None, CLIENT_IP_HEADER)
    now = time.monotonic()
    attempts = _login_failures[ip]
    while attempts and now - attempts[0] > 900:
        attempts.popleft()
    if len(attempts) >= 5:
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again in 15 minutes.")
    if not secrets.compare_digest(body.password, APP_PASSWORD):
        attempts.append(now)
        raise HTTPException(status_code=401, detail="Incorrect password.")
    _login_failures.pop(ip, None)
    request.session.clear()
    request.session["authenticated"] = True
    return {"ok": True}

@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}

@app.post("/api/downloads", status_code=202)
def create_download(body: DownloadRequest, request: Request):
    account = require_account(request, body.account_id)
    account_id = account["id"]
    try:
        credentials = drive.load_youtube_credentials(account_id)
        if not credentials:
            raise HTTPException(status_code=409, detail="Authorize YouTube upload and Analytics access before starting a transfer.")
        if not drive.load_credentials(account_id):
            raise HTTPException(status_code=409, detail="Connect Google Drive before starting a transfer.")
        if not credentials.has_scopes(["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/yt-analytics.readonly"]):
            raise HTTPException(status_code=409, detail="Authorize YouTube upload and Analytics in the separate YouTube connection flow before starting a transfer.")
    except drive.GoogleReconnectRequired as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    job_id = str(uuid.uuid4())
    create_job(job_id, body.url, body.title, body.description, body.tags, body.privacy_status, body.publish_mode, account_id=account_id)
    return {"id": job_id, "status": "queued"}

@app.get("/api/downloads")
def downloads(request: Request, account_id: str | None = Query(None), limit: int = Query(100, ge=1, le=5000)):
    account_id = require_account(request, account_id)["id"]
    return {"jobs": list_jobs(limit, account_id=account_id), "totals": job_totals(account_id), "publish_slot": account_publish_slot(account_id)}


@app.post("/api/downloads/{job_id}/analytics/refresh")
def refresh_analytics(job_id: str, request: Request, account_id: str | None = Query(None)):
    account_id = require_account(request, account_id)["id"]
    job = get_job(job_id, account_id=account_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if not job.get("youtube_video_id"):
        raise HTTPException(status_code=409, detail="Analytics are available after YouTube publishing completes.")
    try:
        from .youtube import fetch_video_analytics
        import json
        metrics = fetch_video_analytics(job["youtube_video_id"], account_id=account_id)
        update_job(job_id, account_id=account_id, analytics_json=json.dumps(metrics), analytics_updated_at=metrics["refreshed_at"])
        return {"analytics": metrics}
    except Exception as exc:
        logger.exception("Analytics refresh failed for %s", job_id)
        raise HTTPException(status_code=502, detail=f"Could not refresh YouTube analytics: {exc}") from exc

@app.get("/api/downloads/{job_id}")
def download_status(job_id: str, request: Request, account_id: str | None = Query(None)):
    account_id = require_account(request, account_id)["id"]
    job = get_job(job_id, account_id=account_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job

@app.post("/api/downloads/{job_id}/retry", status_code=202)
def retry_download(job_id: str, request: Request, account_id: str | None = Query(None)):
    account_id = require_account(request, account_id)["id"]
    job = get_job(job_id, account_id=account_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job["status"] != "failed":
        raise HTTPException(status_code=409, detail="Only failed jobs can be retried.")
    if not retry_job(job_id, account_id=account_id):
        raise HTTPException(status_code=409, detail="Job could not be queued for retry.")
    return {"id": job_id, "status": "queued"}

@app.post("/api/downloads/{job_id}/approve", status_code=202)
def approve_download(job_id: str, request: Request, account_id: str | None = Query(None)):
    account_id = require_account(request, account_id)["id"]
    job = get_job(job_id, account_id=account_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    if job["status"] != "awaiting_approval" or not job.get("drive_file_id"):
        raise HTTPException(status_code=409, detail="This job is not ready for publishing approval.")
    if not approve_publish(job_id, account_id=account_id):
        raise HTTPException(status_code=409, detail="Could not approve this video for publishing.")
    return {"id": job_id, "status": "queued", "message": "Approved for YouTube publishing."}


@app.get("/auth/google/start")
@app.get("/auth/google/drive/start")
def google_start(request: Request, account_id: str | None = Query(None)):
    require_login(request)
    owner_id = request.session.get("clipvault_account_id")
    if owner_id:
        require_account(request, account_id)
        account_id = owner_id
    elif account_id not in (None, "legacy"):
        raise HTTPException(status_code=404, detail="Account not found.")
    return _google_start(request, "drive", account_id or "legacy")


@app.get("/auth/google/youtube/start")
def google_youtube_start(request: Request, account_id: str | None = Query(None)):
    require_login(request)
    owner_id = request.session.get("clipvault_account_id")
    if owner_id:
        require_account(request, account_id)
        account_id = owner_id
    elif account_id not in (None, "legacy"):
        raise HTTPException(status_code=404, detail="Account not found.")
    return _google_start(request, "youtube", account_id or "legacy")


def _google_start(request: Request, service: str, account_id: str):
    try:
        flow = drive.create_oauth_flow(service=service)
        authorization_url, state = flow.authorization_url(access_type="offline", include_granted_scopes="false", prompt="consent", code_challenge_method="S256")
        request.session["oauth_state"] = state
        request.session["oauth_service"] = service
        request.session["oauth_account_id"] = account_id
        request.session["oauth_code_verifier"] = flow.code_verifier
        return RedirectResponse(authorization_url)
    except Exception as exc:
        logger.exception("Could not start Google OAuth")
        raise HTTPException(status_code=503, detail="Google OAuth is not configured correctly.") from exc

@app.get("/auth/google/callback")
def google_callback(request: Request, state: str | None = None, code: str | None = None, error: str | None = None):
    if error:
        return RedirectResponse("/?google=error")
    expected = request.session.pop("oauth_state", None)
    expected_service = request.session.pop("oauth_service", None)
    account_id = request.session.pop("oauth_account_id", "legacy")
    if not expected or not state or not secrets.compare_digest(expected, state) or expected_service not in {"drive", "youtube"}:
        raise HTTPException(status_code=400, detail="Invalid OAuth state. Start the connection process again.")
    try:
        flow = drive.create_oauth_flow(service=expected_service)
        flow.code_verifier = request.session.pop("oauth_code_verifier", None)
        if not code:
            raise ValueError("Google did not return an authorization code.")
        flow.fetch_token(code=code)
        # Use the verified Google identity—not the shared app password or the
        # manually selected dropdown—to determine the ClipVault account.
        google_email = drive.get_google_identity_email(flow.credentials)
        linked_account = create_or_get_account(google_email)
        account_id = linked_account["id"]
        request.session["clipvault_account_id"] = account_id
        request.session["clipvault_google_email"] = google_email
        drive.save_credentials(flow.credentials, service=expected_service, account_id=account_id, google_email=google_email)
        connection = drive.drive_status(account_id)
        if connection.get("connected") and connection.get("youtube_upload_scope") and connection.get("youtube_analytics_scope"):
            from .database import clear_publish_pause
            clear_publish_pause()
        return RedirectResponse(f"/?google={expected_service}_connected&account_id={account_id}")
    except Exception as exc:
        logger.exception("Google OAuth callback failed")
        raise HTTPException(status_code=400, detail="Google authorization failed. Check OAuth configuration and retry.") from exc

@app.get("/health")
def health():
    task = getattr(app.state, "worker_task", None)
    worker_alive = bool(task and not task.done())
    try:
        from .database import connect
        with connect() as db:
            db.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    healthy = worker_alive and db_ok
    return {"status": "ok" if healthy else "degraded", "worker": "running" if worker_alive else "stopped", "database": "ok" if db_ok else "error"}

@app.get("/api/health")
def api_health():
    return health()
