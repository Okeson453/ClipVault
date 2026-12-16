"""YouTube Data API upload stage. Videos are always sourced from verified Drive files."""
import re
import time
from pathlib import Path
from .config import YOUTUBE_CATEGORY_ID, YOUTUBE_DEFAULT_TAGS, YOUTUBE_DESCRIPTION_TEMPLATE, YOUTUBE_TITLE_PREFIX, MAX_UPLOAD_RETRIES, YOUTUBE_CHUNK_SIZE, YOUTUBE_CHUNK_SIZE_MB
from .database import update_job
from .metadata import append_hashtags, extract_hashtags, merge_hashtags


def build_metadata(source_title: str, source_description: str | None, job_id: str, *, custom_title=None, custom_description=None, custom_tags=None, custom_hashtags=None, privacy_status="public") -> dict:
    title = re.sub(r'\s+', ' ', (source_title or 'New video').strip()).replace('<', '').replace('>', '')
    title = re.sub(r'\s*[|•]\s*(TikTok|TikTok video).*$', '', title, flags=re.I).strip()
    selected_title = (custom_title or title).strip()
    if YOUTUBE_TITLE_PREFIX and not selected_title.startswith(YOUTUBE_TITLE_PREFIX):
        selected_title = f"{YOUTUBE_TITLE_PREFIX}{selected_title}"
    title = selected_title.translate(str.maketrans({"<": "‹", ">": "›"})).strip()[:100]
    original = re.sub(r'\s+', ' ', (source_description or '').strip())
    description = custom_description.strip() if custom_description and custom_description.strip() else YOUTUBE_DESCRIPTION_TEMPLATE.format(title=title, source_description=original)
    hashtags = merge_hashtags(extract_hashtags(source_description), custom_hashtags, extract_hashtags(description))
    description = append_hashtags(description, hashtags)
    hashtag_tags = [item.lstrip("#") for item in hashtags]
    clean_tags = [str(tag).strip()[:30] for tag in [*(custom_tags or []), *hashtag_tags] if str(tag).strip()]
    tags = list(dict.fromkeys([*clean_tags, *YOUTUBE_DEFAULT_TAGS]))[:30]
    while tags and sum(len(tag) for tag in tags) + len(tags) - 1 > 450:
        tags.pop()
    # Add useful terms from the source title without requiring a paid metadata model.
    for word in re.findall(r'[A-Za-z0-9]{4,}', source_title or ''):
        if word.lower() not in {t.lower() for t in tags}:
            tags.append(word[:30])
        if len(tags) >= 30:
            break
    description = description.translate(str.maketrans({"<": "‹", ">": "›"}))
    description = description.encode("utf-8")[:4900].decode("utf-8", errors="ignore")
    return {"snippet": {"title": title, "description": description[:5000], "tags": tags, "categoryId": YOUTUBE_CATEGORY_ID},
            "status": {"privacyStatus": privacy_status, "selfDeclaredMadeForKids": False}}


def upload_to_youtube(path: Path, metadata: dict, job_id: str, account_id: str = "legacy") -> dict:
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    from googleapiclient.errors import HttpError
    from .drive import load_youtube_credentials
    creds = load_youtube_credentials() if account_id == "legacy" else load_youtube_credentials(account_id)
    if not creds:
        raise RuntimeError("Google authorization is missing or expired. Reconnect Google with YouTube upload permission.")
    service = build('youtube', 'v3', credentials=creds, cache_discovery=False)
    size = path.stat().st_size

    def new_request():
        media = MediaFileUpload(str(path), mimetype='video/mp4', resumable=True, chunksize=YOUTUBE_CHUNK_SIZE)
        return service.videos().insert(part='snippet,status', body=metadata, media_body=media)

    # YouTube has no idempotency key. Once the last bytes may have been sent,
    # only the same resumable session can safely be retried.
    request, failures, errored, finalizing = new_request(), 0, False, False
    while True:
        # After an error the library first re-reads the server offset, which can
        # be one chunk ahead of ours.
        reach = YOUTUBE_CHUNK_SIZE * (2 if errored else 1)
        if not finalizing and request.resumable_progress + reach >= size:
            update_job(job_id, account_id=account_id, upload_unconfirmed=1)
            finalizing = True
        try:
            status, response = request.next_chunk(num_retries=3)
        except Exception as exc:
            code = exc.resp.status if isinstance(exc, HttpError) else None
            started = request.resumable_uri is not None
            failures += 1
            if failures < MAX_UPLOAD_RETRIES:
                if code in {404, 410} and not finalizing:
                    request, errored = new_request(), False
                    continue
                if code is None or code in {408, 429, 500, 502, 503, 504}:
                    errored = started
                    time.sleep(min(60, 2 ** failures))
                    continue
            if finalizing and (not started or code in {400, 401, 403, 429}):
                update_job(job_id, account_id=account_id, upload_unconfirmed=0)  # definitely not created
            raise
        errored = False
        if response is not None:
            video_id = response['id']
            return {"id": video_id, "url": f"https://www.youtube.com/watch?v={video_id}"}
        if status:
            update_job(job_id, account_id=account_id, stage=f'youtube-uploading-{YOUTUBE_CHUNK_SIZE_MB}MiB-chunks', youtube_progress=round(status.progress() * 100, 1))


def fetch_video_analytics(video_id: str, account_id: str = "legacy") -> dict:
    """Fetch lifetime channel-owner analytics for one published video."""
    from datetime import date, timedelta
    from googleapiclient.discovery import build
    from .drive import load_youtube_credentials
    creds = load_youtube_credentials() if account_id == "legacy" else load_youtube_credentials(account_id)
    if not creds or not creds.has_scopes(["https://www.googleapis.com/auth/yt-analytics.readonly"]):
        raise RuntimeError("YouTube Analytics permission is missing. Reconnect Google and grant analytics read access.")
    service = build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)
    response = service.reports().query(
        ids="channel==MINE",
        startDate=(date.today() - timedelta(days=3650)).isoformat(),
        endDate=date.today().isoformat(),
        metrics="views,estimatedMinutesWatched,averageViewDuration,likes,comments,subscribersGained",
        filters=f"video=={video_id}",
    ).execute()
    headers = [item.get("name") for item in response.get("columnHeaders", [])]
    values = response.get("rows", [[]])[0] if response.get("rows") else []
    result = dict(zip(headers, values))
    result["video_id"] = video_id
    result["refreshed_at"] = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
    return result
