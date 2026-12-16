import base64
import hashlib
import json
import os
import time
from pathlib import Path
from cryptography.fernet import Fernet, InvalidToken
from google.auth.transport.requests import Request
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from googleapiclient.errors import HttpError
from datetime import datetime
from . import database
from .config import CLIENT_SECRET_FILE, GOOGLE_CLIENT_SECRET_JSON, GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, TOKEN_FILE, YOUTUBE_TOKEN_FILE, PUBLIC_BASE_URL, GOOGLE_DRIVE_FOLDER_ID, SESSION_SECRET, MAX_UPLOAD_RETRIES, DATA_DIR, YOUTUBE_CHUNK_SIZE

class GoogleReconnectRequired(RuntimeError):
    """Stored Google authorization must be renewed by the account owner."""


IDENTITY_SCOPES = ["openid", "email"]
DRIVE_SCOPES = [*IDENTITY_SCOPES, "https://www.googleapis.com/auth/drive.file"]
YOUTUBE_SCOPES = [*IDENTITY_SCOPES, "https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/yt-analytics.readonly"]
LEGACY_TOKEN_FILE = DATA_DIR / "google_token.json"


def _cipher():
    key = base64.urlsafe_b64encode(hashlib.sha256(SESSION_SECRET.encode()).digest())
    return Fernet(key)


def _client_config() -> dict | None:
    """Return Google OAuth client config from env vars when no JSON file exists."""
    if GOOGLE_CLIENT_SECRET_JSON:
        try:
            parsed = json.loads(GOOGLE_CLIENT_SECRET_JSON)
        except json.JSONDecodeError as exc:
            raise ValueError("GOOGLE_CLIENT_SECRET_JSON is not valid JSON.") from exc
        if not isinstance(parsed, dict) or ("web" not in parsed and "installed" not in parsed):
            raise ValueError("GOOGLE_CLIENT_SECRET_JSON must contain a 'web' or 'installed' client object.")
        return parsed
    if GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET:
        return {
            "web": {
                "client_id": GOOGLE_CLIENT_ID,
                "client_secret": GOOGLE_CLIENT_SECRET,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [f"{PUBLIC_BASE_URL}/auth/google/callback"],
            }
        }
    return None


def oauth_configured() -> bool:
    if CLIENT_SECRET_FILE.is_file():
        return True
    try:
        return _client_config() is not None
    except ValueError:
        return False


def _load_credentials(token_file: Path, migrate_legacy: bool = False):
    if migrate_legacy and not token_file.exists() and LEGACY_TOKEN_FILE != token_file and LEGACY_TOKEN_FILE.exists():
        # One-time migration from the original ClipVault V2 plaintext token file.
        legacy = Credentials.from_authorized_user_file(str(LEGACY_TOKEN_FILE))
        save_credentials(legacy, token_file=token_file)
        LEGACY_TOKEN_FILE.unlink(missing_ok=True)
    if not token_file.exists():
        return None
    stored = token_file.read_bytes()
    try:
        raw = _cipher().decrypt(stored)
        creds = Credentials.from_authorized_user_info(json.loads(raw))
    except InvalidToken:
        # Also support upgrades where GOOGLE_TOKEN_FILE still points to the old
        # plaintext path. Encrypt in place using an atomic replacement.
        try:
            creds = Credentials.from_authorized_user_info(json.loads(stored))
            save_credentials(creds, token_file=token_file)
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Stored Google credentials cannot be decrypted. Check SESSION_SECRET and reconnect Drive.") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise RuntimeError("Stored Google credentials are invalid. Reconnect Google Drive.") from exc
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            save_credentials(creds, token_file=token_file)
        except RefreshError as exc:
            raise GoogleReconnectRequired("Google authorization expired or was revoked. Reconnect Google from ClipVault.") from exc
    return creds if creds and creds.valid else None


def _account_credentials(account_id: str, service: str):
    account = database.get_account(account_id)
    if not account or account.get("status") != "active":
        return None
    stored = database.get_google_account(account_id, service=service, include_tokens=True)
    if not stored:
        # Import the existing global credentials into the designated legacy account
        # on first use; subsequent refreshes update only that account's database row.
        if account_id == "legacy":
            legacy = _load_credentials(TOKEN_FILE if service == "drive" else YOUTUBE_TOKEN_FILE,
                                       migrate_legacy=(service == "drive"))
            if legacy:
                _save_account_credentials(account_id, service, legacy)
                return legacy
        return None
    config = _client_config() or (json.loads(CLIENT_SECRET_FILE.read_text()) if CLIENT_SECRET_FILE.is_file() else {})
    client = config.get("web") or config.get("installed") or {}
    scopes = DRIVE_SCOPES if service == "drive" else YOUTUBE_SCOPES
    expiry = datetime.fromisoformat(stored["token_expiry"]) if stored.get("token_expiry") else None
    creds = Credentials(token=stored.get("access_token"), refresh_token=stored.get("refresh_token"),
        token_uri=client.get("token_uri", "https://oauth2.googleapis.com/token"),
        client_id=client.get("client_id", GOOGLE_CLIENT_ID), client_secret=client.get("client_secret", GOOGLE_CLIENT_SECRET),
        scopes=scopes, expiry=expiry)
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise GoogleReconnectRequired("Google authorization expired or was revoked. Reconnect this account from ClipVault.") from exc
        _save_account_credentials(account_id, service, creds, google_email=google_email)
    return creds if creds.valid else None


def _save_account_credentials(account_id: str, service: str, creds, google_email: str | None = None):
    old = database.get_google_account(account_id, service=service) or {}
    expiry = creds.expiry.isoformat() if creds.expiry else None
    database.save_google_account(account_id, service=service, google_email=google_email or old.get("google_email"),
        access_token=creds.token, refresh_token=creds.refresh_token, token_expiry=expiry,
        drive_folder_id=old.get("drive_folder_id"), youtube_channel_id=old.get("youtube_channel_id"))


def load_credentials(account_id: str = "legacy"):
    return _account_credentials(account_id, "drive")


def load_youtube_credentials(account_id: str = "legacy"):
    return _account_credentials(account_id, "youtube")


def save_credentials(creds, service: str = "drive", token_file: Path | None = None, account_id: str | None = None, google_email: str | None = None):
    if account_id:
        if service not in {"drive", "youtube"}:
            raise ValueError("Unknown Google authorization service.")
        _save_account_credentials(account_id, service, creds, google_email=google_email)
        return
    if token_file is None:
        if service not in {"drive", "youtube"}:
            raise ValueError("Unknown Google authorization service.")
        token_file = TOKEN_FILE if service == "drive" else YOUTUBE_TOKEN_FILE
    encrypted = _cipher().encrypt(creds.to_json().encode())
    tmp = token_file.with_suffix(token_file.suffix + ".tmp")
    tmp.write_bytes(encrypted)
    os.chmod(tmp, 0o600)
    tmp.replace(token_file)


def get_google_identity_email(creds) -> str:
    """Return the verified Google email authorized by this OAuth consent."""
    from google.auth.transport.requests import AuthorizedSession
    response = AuthorizedSession(creds).get("https://openidconnect.googleapis.com/v1/userinfo", timeout=20)
    response.raise_for_status()
    payload = response.json()
    email = str(payload.get("email") or "").strip().lower()
    if not email or payload.get("email_verified") not in (True, "true", "True"):
        raise RuntimeError("Google did not return a verified email address. Reconnect and grant email identity access.")
    return email


def create_oauth_flow(service: str = "drive", redirect_uri: str | None = None):
    scopes = DRIVE_SCOPES if service == "drive" else YOUTUBE_SCOPES if service == "youtube" else None
    if scopes is None:
        raise ValueError("Unknown Google authorization service.")
    if CLIENT_SECRET_FILE.is_file():
        flow = Flow.from_client_secrets_file(str(CLIENT_SECRET_FILE), scopes=scopes)
    else:
        config = _client_config()
        if config is None:
            raise RuntimeError(f"Google OAuth client file not found: {CLIENT_SECRET_FILE}")
        flow = Flow.from_client_config(config, scopes=scopes)
    flow.redirect_uri = redirect_uri or f"{PUBLIC_BASE_URL}/auth/google/callback"
    return flow


def drive_status(account_id: str = "legacy"):
    record = database.get_google_account(account_id, service="drive") or {}
    try:
        drive_creds = load_credentials(account_id)
        youtube_creds = load_youtube_credentials(account_id)
    except GoogleReconnectRequired:
        return {"configured": oauth_configured(), "connected": False, "reconnect_required": True, "folder_configured": bool(record.get("drive_folder_id") or GOOGLE_DRIVE_FOLDER_ID), "youtube_upload_scope": False, "youtube_analytics_scope": False}
    youtube_scope = bool(youtube_creds and youtube_creds.has_scopes(["https://www.googleapis.com/auth/youtube.upload"]))
    analytics_scope = bool(youtube_creds and youtube_creds.has_scopes(["https://www.googleapis.com/auth/yt-analytics.readonly"]))
    return {"configured": oauth_configured(), "connected": bool(drive_creds), "folder_configured": bool(record.get("drive_folder_id") or GOOGLE_DRIVE_FOLDER_ID), "youtube_upload_scope": youtube_scope, "youtube_analytics_scope": analytics_scope}


def upload_file(path: Path, filename: str, mime_type: str = "video/mp4", job_id: str | None = None, account_id: str = "legacy") -> dict:
    creds = load_credentials(account_id)
    if not creds:
        raise RuntimeError("Google Drive is not connected. Reconnect Drive from the app.")
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    metadata = {"name": filename}
    if job_id:
        metadata["appProperties"] = {"clipvaultJobId": job_id}
    google_account = database.get_google_account(account_id, service="drive") or {}
    folder_id = google_account.get("drive_folder_id") or GOOGLE_DRIVE_FOLDER_ID
    if folder_id:
        metadata["parents"] = [folder_id]
    expected_size = path.stat().st_size
    # Idempotency: if the process died after Drive committed an upload but
    # before SQLite recorded completion, reuse the already-uploaded file.
    if job_id:
        escaped_job = job_id.replace("\\", "\\\\").replace("'", "\\'")
        existing = service.files().list(q=f"appProperties has {{ key='clipvaultJobId' and value='{escaped_job}' }} and trashed=false", spaces="drive", pageSize=5, fields="files(id,name,size,webViewLink)").execute().get("files", [])
        for item in existing:
            if int(item.get("size", -1)) == expected_size:
                return {"id": item["id"], "name": item.get("name", filename), "size": expected_size,
                        "webViewLink": item.get("webViewLink") or f"https://drive.google.com/file/d/{item['id']}/view"}
            service.files().delete(fileId=item["id"]).execute()
    last_error = None
    for attempt in range(1, MAX_UPLOAD_RETRIES + 1):
        media = MediaFileUpload(str(path), mimetype=mime_type, resumable=True, chunksize=YOUTUBE_CHUNK_SIZE)
        request = service.files().create(body=metadata, media_body=media, fields="id,name,mimeType,size,webViewLink")
        try:
            response = None
            while response is None:
                _, response = request.next_chunk(num_retries=3)
            remote = service.files().get(fileId=response["id"], fields="id,name,mimeType,size,webViewLink").execute()
            local_size = expected_size
            if int(remote.get("size", -1)) != local_size:
                service.files().delete(fileId=remote["id"]).execute()
                raise RuntimeError("Drive upload verification failed: remote size does not match local file size.")
            return {"id": remote["id"], "name": remote.get("name", filename), "size": local_size,
                    "webViewLink": remote.get("webViewLink") or f"https://drive.google.com/file/d/{remote['id']}/view"}
        except HttpError as exc:
            last_error = exc
            if exc.resp.status not in {408, 429, 500, 502, 503, 504} or attempt == MAX_UPLOAD_RETRIES:
                raise
        except Exception as exc:
            last_error = exc
            if attempt == MAX_UPLOAD_RETRIES:
                raise
        time.sleep(min(60, 2 ** attempt))
    raise RuntimeError(f"Google Drive upload failed after retries: {last_error}")


def download_drive_file(file_id: str, destination: Path, account_id: str = "legacy") -> Path:
    """Restore the already-verified Drive artifact for a YouTube retry."""
    from googleapiclient.http import MediaIoBaseDownload
    creds = load_credentials(account_id)
    if not creds:
        raise RuntimeError("Google Drive is not connected.")
    service = build("drive", "v3", credentials=creds, cache_discovery=False)
    request = service.files().get_media(fileId=file_id)
    with destination.open("wb") as handle:
        downloader = MediaIoBaseDownload(handle, request, chunksize=YOUTUBE_CHUNK_SIZE)
        done = False
        while not done:
            _, done = downloader.next_chunk(num_retries=3)
    if not destination.exists() or destination.stat().st_size <= 0:
        raise RuntimeError("Could not restore the stored Drive video.")
    return destination
