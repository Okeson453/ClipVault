import json
import re
import shutil
from pathlib import Path
from .config import DOWNLOAD_DIR, MAX_VIDEO_GB
from .database import update_job, fail_or_retry
from .drive import upload_file, download_drive_file
from .validation import validate_tiktok_url
from .watermark import apply_watermark
from .youtube import build_metadata, upload_to_youtube
from .metadata import append_hashtags, extract_hashtags, generate_metadata, merge_hashtags


def _safe_filename(value: str) -> str:
    value = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", value).strip(" .")
    return (value[:150] or "tiktok_video")


def process_job(job: dict):
    job_id, url, attempt, max_attempts = job["id"], job["url"], job["attempt"], job["max_attempts"]
    account_id = job.get("account_id") or "legacy"
    work_dir = DOWNLOAD_DIR / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        current = __import__("app.database", fromlist=["get_job"]).get_job(job_id, account_id=account_id) or job
        if current.get("drive_file_id"):
            raise RuntimeError("Drive-verified jobs must be handled by the publishing queue, not the download worker.")
        update_job(job_id, account_id=account_id, status="processing", stage="downloading", progress=0)
        def progress_hook(data):
            if data.get("status") == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate")
                downloaded = data.get("downloaded_bytes", 0)
                percent = min(88.0, downloaded / total * 88.0) if total else 0.0
                update_job(job_id, account_id=account_id, stage="downloading", progress=round(percent, 1))
            elif data.get("status") == "finished":
                update_job(job_id, account_id=account_id, stage="merging", progress=90)
        import yt_dlp
        options = {
            "format": "bestvideo*+bestaudio/best",
            "outtmpl": str(work_dir / "%(title).150B-%(id)s.%(ext)s"),
            "merge_output_format": "mp4", "noplaylist": True, "playlist_items": "1",
            "restrictfilenames": True, "continuedl": False,
            "retries": 5, "fragment_retries": 5, "socket_timeout": 30,
            "progress_hooks": [progress_hook], "quiet": True, "no_warnings": True,
            "max_filesize": int(MAX_VIDEO_GB * 1024**3),
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=True)
            title = info.get("title") or "TikTok video"
            source_description = info.get("description") or ""
            source_tag_values = []
            for item in info.get("tags") or []:
                if isinstance(item, dict):
                    item = item.get("name") or item.get("hashtag") or ""
                if isinstance(item, str) and item.strip():
                    source_tag_values.append("#" + item.strip().lstrip("#"))
            source_hashtags = merge_hashtags(extract_hashtags(source_description), source_tag_values)
            source_description = append_hashtags(source_description, source_hashtags, limit=3500)
        candidates = [p for p in work_dir.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".mkv", ".webm", ".mov"}]
        if not candidates:
            raise RuntimeError("yt-dlp produced no video file. Check source availability and FFmpeg installation.")
        video_path = max(candidates, key=lambda p: p.stat().st_size)
        size = video_path.stat().st_size
        if size <= 0 or size > MAX_VIDEO_GB * 1024**3:
            raise RuntimeError(f"Video is empty or exceeds the configured {MAX_VIDEO_GB:g} GB limit.")
        update_job(job_id, account_id=account_id, stage="watermarking", progress=92)
        video_path = apply_watermark(video_path)
        size = video_path.stat().st_size
        if size <= 0 or size > MAX_VIDEO_GB * 1024**3:
            raise RuntimeError(f"Watermarked video is empty or exceeds the configured {MAX_VIDEO_GB:g} GB limit.")
        final_name = _safe_filename(title) + ".mp4"
        generated = generate_metadata(title, source_description)
        metadata = build_metadata(title, source_description, job_id,
            custom_title=current.get("custom_title") or generated.get("title"),
            custom_description=current.get("custom_description") or generated.get("description"),
            custom_tags=(current.get("custom_tags") or "").split(",") + generated.get("tags", []),
            custom_hashtags=generated.get("hashtags", []),
            privacy_status=current.get("privacy_status") or "public")
        metadata_json = json.dumps(metadata, ensure_ascii=False)
        update_job(job_id, account_id=account_id, title=title, source_description=source_description, filename=final_name, file_size=size, metadata_json=metadata_json, stage="uploading-to-drive", progress=94)
        uploaded = upload_file(video_path, final_name, "video/mp4", job_id=job_id) if account_id == "legacy" else upload_file(video_path, final_name, "video/mp4", job_id=job_id, account_id=account_id)
        # Persist Drive receipt before any YouTube operation. This is the recovery checkpoint.
        update_job(job_id, account_id=account_id, drive_file_id=uploaded["id"], drive_url=uploaded["webViewLink"], file_size=uploaded["size"], filename=uploaded["name"], stage="drive-stored", progress=96)

        current = __import__("app.database", fromlist=["get_job"]).get_job(job_id, account_id=account_id) or {}
        if current.get("publish_mode") == "review" and not current.get("publish_approved") and not current.get("youtube_video_id"):
            update_job(job_id, account_id=account_id, status="awaiting_approval", stage="awaiting-approval", progress=96, error=None, next_attempt_at=None)
            return
        if current.get("youtube_video_id"):
            update_job(job_id, account_id=account_id, status="completed", stage="completed", progress=100, youtube_progress=100, error=None, next_attempt_at=None)
            return
        if not current.get("drive_file_id"):
            raise RuntimeError("Publishing blocked: Drive storage has not been verified.")
        # YouTube publication is handled by the global 3-hour scheduler.
        update_job(job_id, account_id=account_id, status="pending_upload", stage="pending-upload-slot", progress=96, error=None, next_attempt_at=None)
    except Exception as exc:
        fail_or_retry(job_id, f"{type(exc).__name__}: {exc}", attempt, max_attempts)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)



def publish_job(job: dict):
    """Publish an already Drive-verified video after the global scheduler grants a slot."""
    import json
    from .database import get_job, fail_publish
    from .drive import download_drive_file
    job_id = job["id"]
    account_id = job.get("account_id") or "legacy"
    work_dir = DOWNLOAD_DIR / job_id
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        current = get_job(job_id, account_id=account_id) or {}
        if not current.get("drive_file_id"):
            raise RuntimeError("Cannot publish: verified Google Drive artifact is missing.")
        if current.get("youtube_video_id"):
            update_job(job_id, account_id=account_id, status="completed", stage="completed", progress=100, youtube_progress=100)
            return
        video_path = (download_drive_file(current["drive_file_id"], work_dir / (current.get("filename") or "clipvault.mp4")) if account_id == "legacy" else download_drive_file(current["drive_file_id"], work_dir / (current.get("filename") or "clipvault.mp4"), account_id=account_id))
        if current.get("metadata_json"):
            metadata = json.loads(current["metadata_json"])
        else:
            source_title = current.get("title") or "Video"
            generated = generate_metadata(source_title, current.get("source_description") or "")
            metadata = build_metadata(source_title, current.get("source_description") or "", job_id,
                custom_title=current.get("custom_title") or generated.get("title"),
                custom_description=current.get("custom_description") or generated.get("description"),
                custom_tags=(current.get("custom_tags") or "").split(",") + generated.get("tags", []),
                custom_hashtags=generated.get("hashtags", []),
                privacy_status=current.get("privacy_status") or "public")
        update_job(job_id, account_id=account_id, stage="youtube-uploading", progress=98)
        result = upload_to_youtube(video_path, metadata, job_id) if account_id == "legacy" else upload_to_youtube(video_path, metadata, job_id, account_id=account_id)
        from .database import mark_publish_completed
        update_job(job_id, account_id=account_id, youtube_video_id=result["id"], youtube_url=result["url"], youtube_progress=100, status="completed", stage="completed", progress=100, error=None, next_attempt_at=None, upload_unconfirmed=0)
        mark_publish_completed()
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        from .publish_errors import classify_publish_failure
        permanent, global_pause_seconds, pause_reason = classify_publish_failure(exc)
        latest = get_job(job_id, account_id=account_id) or {}
        if latest.get("youtube_video_id"):
            return
        if latest.get("upload_unconfirmed"):
            from .database import mark_publish_completed, UNCONFIRMED_MESSAGE
            update_job(job_id, account_id=account_id, status="failed", stage="publish-unconfirmed", error=f"{UNCONFIRMED_MESSAGE} ({message})"[:1000], next_attempt_at=None)
            mark_publish_completed()  # it may count as a publish, so keep the spacing
            return
        if exc.__class__.__name__ == "GoogleReconnectRequired":
            fail_publish(job_id, message, global_pause_seconds=0, pause_reason="Google authorization expired; reconnect Google to resume publishing.", manual_pause=True)
        else:
            fail_publish(job_id, message, permanent=permanent, global_pause_seconds=global_pause_seconds, pause_reason=pause_reason)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
