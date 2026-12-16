# ClipVault V2.5.9

ClipVault accepts a public TikTok video URL, downloads the best stream yt-dlp can access, merges separate audio/video streams with FFmpeg when required, applies the OKESON tiled watermark, stores the result in Google Drive, verifies the stored file, then publishes it publicly to the connected YouTube channel. The browser does not download the video; all media processing happens on the server.

Use this only for videos you own or are authorized to download. ClipVault does not bypass private-video restrictions, DRM, access controls, or creator watermarks. Source availability and permitted downloading vary by video, region, account, and platform policy.

## Multi-account data isolation

Each browser session is bound to exactly one ClipVault account, selected by the verified Google email returned through OAuth. The shared `APP_PASSWORD` remains the app-wide gate (required in production), but it does not identify or choose an account. After entering that password, each person connects their own Google account; ClipVault then shows only that person’s credentials, settings, and jobs. Account IDs supplied by the browser are checked against the signed session, and account listing/creation cannot be used to switch into another person’s workspace. Use the same Google email for Drive and YouTube so both service credentials attach to the same ClipVault account. On a shared device, use **Sign out / switch person** before another person signs in and connects their Google account.

There is no separate ClipVault username or per-person app password. Google OAuth is the per-person identity step; a session that has only passed the shared app password cannot view account data until it connects Google. Google OAuth can create or select an account automatically. Changing the active Google identity requires completing OAuth again, which changes the session’s account binding.

SQLite migrations create a one-time `jobs.sqlite3.pre-multi-account.bak` backup before schema changes and move existing jobs into `legacy@clipvault.local` (account ID `legacy`). Existing encrypted token files are imported into the legacy account when first used. Because legacy data predates verified per-person ownership, it is intentionally not shown to any Google identity automatically; an administrator must assign/migrate it to the rightful account before users can access it. OAuth token rows are encrypted using a key derived from `SESSION_SECRET`; preserve that secret across restarts and deployments. To roll back, stop the app and call `app.database.rollback_migration()` before restoring/starting the old code; this restores the pre-migration database backup, so later account changes will not be retained.

The current publishing cadence remains a shared three-hour scheduler across accounts; account credentials, folders, and job history remain separate.

## V2.5

### Three-hour YouTube publishing scheduler and analytics dashboard
- Videos are downloaded, watermarked, metadata-enriched, and stored in Google Drive as soon as submitted.
- A durable SQLite scheduler reserves at least three hours between completed YouTube uploads (configurable with `YOUTUBE_PUBLISH_INTERVAL_HOURS`, default `3`). Additional submissions remain in `pending_upload` and publish FIFO when the next slot opens.
- Manual-review mode remains supported; approved videos join the same scheduled queue.
- Dashboard tracks pending/publishing/published videos and exposes per-video views, estimated watch minutes, average view duration, likes, comments, and subscribers gained. Analytics refresh is on-demand to avoid unnecessary API quota usage.
- Google OAuth requests Drive and YouTube permissions in separate consent flows to avoid Google's incompatible-scope `invalid_request` error. Drive and YouTube credentials are encrypted and stored separately.

## V2.4 reliability and publishing changes

- SQLite-backed durable queue and job history on a persistent volume.
- Ordered pipeline: TikTok download → FFmpeg merge/watermark → verified Google Drive storage → public YouTube upload.
- Drive file ID and generated metadata are committed to SQLite before YouTube starts. A YouTube retry restores the video from Drive instead of downloading TikTok again.
- Google Drive and YouTube media transfers use resumable uploads with configurable 8 MiB or 16 MiB chunks (`YOUTUBE_CHUNK_SIZE_MB`, default 16 MiB). Chunks are multiples of YouTube's 256 KB alignment requirement. At 16 MiB, a 180–750 MB file takes roughly 11–45 chunk requests; at 8 MiB, roughly 22–90. Transfer duration still depends on network throughput.
- YouTube upload progress is persisted in job history; Google client retries transient chunk failures within the active worker process.
- DeepSeek V4.1 Flash (`deepseek-flash`) generates the YouTube title, description, tags and hashtags. Set `DEEPSEEK_API_KEY`; if the API is unavailable or the key is absent, deterministic local metadata is used instead.
- TikTok caption hashtags and structured extractor tags are carried into YouTube's description and tag list; relevant related hashtags are added when available. Watermark encoding defaults to H.264 CRF 18 for better visual quality while retaining the source resolution; set `WATERMARK_CRF` between 16 and 23 to tune quality versus output size.
- Each job can publish immediately after Drive verification or pause in `awaiting_approval`. Review mode exposes the verified Drive file and generated metadata in the dashboard; **Approve & publish publicly** releases the job to the worker. Approval survives restarts.
- Public visibility remains the default; the job form also supports Unlisted and Private.
- Continuous worker starts with the FastAPI lifespan and polls the queue without requiring the browser to remain open.
- Interrupted `processing` jobs are recovered on restart and queued again, subject to the retry limit.
- Exponential retry scheduling for failed downloads/uploads; terminal failures can be manually retried from the UI.
- FFmpeg watermark encoding limits filter threading to one and H.264 encoder threads to `FFMPEG_THREADS` (default `2`) to reduce peak memory on small hosts. A process exit of `-9` is reported as SIGKILL and usually indicates the host memory limit was exceeded; lower this setting to `1` or increase service memory if it recurs.
- Google Drive upload idempotency uses a Drive `appProperties` job key, preventing duplicate uploads when a process restarts after Drive committed a file but before the database recorded completion.
- Remote upload size is verified against the local file before the job is marked complete.
- OAuth tokens are encrypted at rest using a key derived from `SESSION_SECRET`; a legacy V2 plaintext token is migrated once to encrypted storage. If Google refresh returns `invalid_grant` or a revoked-token error, the dashboard remains accessible and shows Reconnect instead of returning a configuration 500.
- Startup cleanup removes orphaned job directories without deleting queued jobs.
- OAuth state protection and encrypted token storage require a strong session secret. Production also requires the existing shared application password; it remains a common access gate rather than a per-person identity. Each person must additionally connect a Google account before viewing or changing account data.
- Railway native Python deployment is the default. Docker and Docker Compose remain supported alternatives.

## Architecture and operating constraints

```text
Mobile / Desktop browser
        |
        | HTTPS + session cookie
        v
FastAPI web process (one Uvicorn worker)
        |
        | create durable job
        v
SQLite queue on persistent volume (/app/data/jobs.sqlite3)
        |
        | continuous worker in same process
        v
yt-dlp -> FFmpeg merge + tiled OKESON watermark -> DeepSeek metadata -> Google Drive resumable upload + size verification -> [optional review gate] -> YouTube resumable upload
        |
        | remote size verification + idempotency key
        v
Google Drive
```

**Important:** V2.4 intentionally uses one Railway service replica and one Uvicorn worker because SQLite is a single-host queue. Do not scale replicas or run multiple services against the same SQLite file. The API and worker stay in the same process, so one always-on Railway service is sufficient. Railway restarts the process after failure; queued jobs survive because the database is on a Volume. In-flight downloads are restarted from the beginning after a process crash, not resumed from a partial FFmpeg/yt-dlp process.

For multi-replica/high-throughput deployment, migrate the queue to PostgreSQL and use independent web and worker services with row-level job leases. That is deliberately not enabled in this SQLite edition.

## Requirements

- Python 3.12+ and FFmpeg for native/local execution.
- A Google Cloud project with Google Drive API and YouTube Data API v3 enabled, plus OAuth client credentials.
- Persistent disk storage. Railway: attach a Volume mounted at `/app/data`.
- A public HTTPS URL for production Google OAuth.

## Google Drive OAuth setup

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create/select a project.
2. Enable **Google Drive API**.
3. Configure the OAuth consent screen. Add your Google account as a test user while the app is in Testing mode. Google refresh tokens for external apps left in Testing mode generally expire after seven days. For a persistent unattended Railway worker, move the consent screen to In production and complete Google verification/audit requirements for the requested sensitive/restricted scopes.
4. Create an OAuth client ID of type **Web application**.
5. Add this exact authorized redirect URI:
   - Local: `http://localhost:8000/auth/google/callback`
   - Railway: `https://YOUR-RAILWAY-DOMAIN/auth/google/callback`
6. Download the OAuth client JSON. Store it on the server at `/app/data/client_secret.json` (Railway Volume) or `data/client_secret.json` locally. Never commit it.
7. ClipVault requests `openid`/`email` to identify the verified Google account, plus `drive.file` in a Drive-only flow and `youtube.upload`/`yt-analytics.readonly` in a separate YouTube-only flow. Connect Drive first, then click **Authorize YouTube** using the same Google email. The separate Drive and YouTube permission scopes are never combined. Google OAuth automatically creates/selects the ClipVault account matching that verified email.

Existing `google_token.enc` and `youtube_token.enc` credentials are imported into the `legacy` account on first read; the original files are retained as migration source. If an earlier ClipVault V2 installation used `data/google_token.json`, V2.4 migrates it to encrypted `google_token.enc` on the first credential read. Keep the same `SESSION_SECRET` used by the previous deployment during the upgrade. If that secret was lost or changed, reconnect Google Drive.

## Recommended deployment: Railway native Python

No local Docker installation is required.

1. Extract this project and push the `tiktok_drive_downloader` directory to a private GitHub repository.
2. In Railway, create a project and deploy that repository. Railway uses `nixpacks.toml` / `railway.json` to install Python and FFmpeg and start Uvicorn.
3. Attach a Railway **Volume** to the service and set its mount path to `/app/data`. This is mandatory. Without it, SQLite job history, OAuth tokens, and temporary files can disappear on redeploy/restart.
4. Add these Railway variables:

   | Variable | Value |
   |---|---|
   | `APP_ENV` | `production` |
   | `SESSION_SECRET` | Random secret, at least 32 characters |
   | `APP_PASSWORD` | Shared app password, at least 16 characters |
   | `PUBLIC_BASE_URL` | `https://YOUR-RAILWAY-DOMAIN` |
   | `DATA_DIR` | `/app/data` |
   | `GOOGLE_CLIENT_SECRET_FILE` | `/app/data/client_secret.json` |
   | `GOOGLE_TOKEN_FILE` | `/app/data/google_token.enc` |
   | `YOUTUBE_TOKEN_FILE` | `/app/data/youtube_token.enc` |
   | `FFMPEG_THREADS` | `2` (set to `1` for lower-memory services; max `4`) |
   | `WATERMARK_CRF` | `18` (range `16`–`23`; lower is higher quality/larger output) |
   | `MAX_VIDEO_GB` | `5` (adjust to available Volume space) |
   | `MAX_JOB_ATTEMPTS` | `4` |
   | `WORKER_POLL_SECONDS` | `3` |
   | `YOUTUBE_CHUNK_SIZE_MB` | `16` (or `8`) |
   | `DEEPSEEK_API_KEY` | Your existing DeepSeek API key |
   | `DEEPSEEK_MODEL` | `deepseek-flash` |

   Generate secrets locally with:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

5. Upload the Google OAuth client JSON to the mounted Volume as `/app/data/client_secret.json`. Do not paste its contents into source code or commit it to GitHub.
6. In Google Cloud Console, add `https://YOUR-RAILWAY-DOMAIN/auth/google/callback` to the OAuth client's authorized redirect URIs. Ensure it exactly matches `PUBLIC_BASE_URL` plus `/auth/google/callback`.
7. Deploy. Verify `https://YOUR-RAILWAY-DOMAIN/health` returns `status: ok`, `worker: running`, and `database: ok`.
8. Each person opens the app, enters the shared `APP_PASSWORD`, and connects Google Drive using their own Google identity. OAuth automatically selects their private ClipVault account. Then separately authorize YouTube using that same Google identity. Submit a public TikTok video URL. The worker stores the watermarked file in Drive first, then publishes it with `privacyStatus=public`.

**Railway scaling:** keep one replica and one Uvicorn worker. Do not use `--workers 2`, multiple replicas, or a second worker service with this SQLite queue. Enable Railway restart-on-failure (already configured in `railway.json`). Monitor Volume usage; video temp files need room for the largest concurrent transfer. V2.4 processes one transfer at a time to avoid concurrent SQLite/volume pressure.

### YouTube API setup

1. In the same Google Cloud project, enable **YouTube Data API v3**.
2. Keep the OAuth consent screen configured and add the Google account that owns the target YouTube channel as a test user if the app remains in Testing mode.
3. After deploying, use **Authorize YouTube** in ClipVault to grant YouTube upload and Analytics access separately from Drive.
4. The connected Google account determines the destination channel. Confirm that it is the intended channel before submitting jobs.
5. YouTube may initially process uploaded videos; a successful API upload does not guarantee immediate public playback. API quota and channel restrictions still apply.

DeepSeek V4.1 Flash (`deepseek-flash`) generates the title, SEO description, YouTube tags and description hashtags. Configure `DEEPSEEK_API_KEY` in Railway; the API base URL and model are configurable with `DEEPSEEK_BASE_URL` and `DEEPSEEK_MODEL`. The model is called with thinking disabled to reduce latency and cost. If the API call fails, ClipVault falls back to local metadata and continues processing. User-supplied title, description and tags override generated fields. Public is the default visibility. Select **Upload automatically after Drive verification** or **Wait for my review and approval** for each job. In review mode, the job remains in `awaiting_approval` until you inspect the Drive copy and metadata and click **Approve & publish publicly**.

## Local run without Docker

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

Install FFmpeg and ensure `ffmpeg` is on `PATH`. Copy `.env.example` to `.env`, then set:

```env
APP_ENV=development
SESSION_SECRET=your-long-random-secret-at-least-32-characters
PUBLIC_BASE_URL=http://localhost:8000
DATA_DIR=./data
GOOGLE_CLIENT_SECRET_FILE=./data/client_secret.json
GOOGLE_TOKEN_FILE=./data/google_token.enc
```

Place the Google OAuth client JSON at `data/client_secret.json`, then run:

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

Open `http://localhost:8000`.

## Optional Docker deployment

Docker support is retained. Docker is not required for Railway native deployment.

```bash
cp .env.example .env
# Edit .env. For Compose, set DATA_DIR=/app/data and the production values.
mkdir -p data
# Place data/client_secret.json in the data directory.
docker compose up -d --build
docker compose logs -f
```

The Compose file persists `/app/data` to `./data`, restarts the service unless stopped, and runs as a non-root user.

## Processing and quality behavior

- Format selector: `bestvideo*+bestaudio/best`.
- FFmpeg merges separate streams into MP4 where supported; it does not re-encode by default, so source quality is preserved.
- If the source only provides a lower-quality stream, ClipVault cannot create a higher-quality original.
- `MAX_VIDEO_GB` limits the maximum source size.
- Temporary job directories are removed after completion/failure. Interrupted jobs are recovered from the durable queue; their partial files are discarded before retry.

## Health and API

- `GET /health` and `GET /api/health` — worker/database health.
- `GET /api/config` — only the signed-in session’s account state; before Google identity is connected it returns an identity-setup state.
- `GET /api/accounts` — returns the session’s account only (or an empty list before identity is established); account creation is automatic during verified Google OAuth.
- `/api/accounts/{account_id}/settings` — read/update settings only when the path account matches the signed-in session.
- Job and OAuth routes are scoped to the session-bound account; a forged account ID is rejected and cannot switch data ownership.
- `GET /auth/google/start` — begin Google OAuth.
- `GET /auth/google/callback` — OAuth callback.
- `POST /api/downloads` — queue `{"url":"https://www.tiktok.com/@creator/video/..."}`.
- `GET /api/downloads` — recent jobs.
- `GET /api/downloads/{job_id}` — job state.
- `POST /api/downloads/{job_id}/retry` — requeue a terminal failed job.
- `POST /api/downloads/{job_id}/approve` — approve a Drive-verified review-mode job for YouTube publishing.
- `/docs` — interactive API documentation.

## Tests

```bash
pip install -r requirements.txt pytest
PYTHONPATH=. pytest -q
python -m compileall -q app
```

## Troubleshooting

- **Health is degraded:** inspect Railway logs; confirm the worker task is alive and `/app/data` is writable.
- **Jobs remain queued:** verify the app process is running and only one replica is configured; check logs for worker/database errors.
- **OAuth redirect mismatch:** `PUBLIC_BASE_URL` and Google Console callback must match exactly.
- **Google asks to reconnect:** preserve `SESSION_SECRET` and the Railway Volume. If either was changed/lost, reconnect Drive.
- **FFmpeg unavailable:** confirm the Railway build installs `ffmpeg` from `nixpacks.toml`.
- **TikTok extraction fails:** update yt-dlp and verify the post is publicly accessible. ClipVault cannot guarantee extraction from every post.
- **Upload retry/duplicates:** V2.4 tags Drive files with a per-job idempotency property and verifies remote file size. If YouTube fails after Drive succeeds, the worker rehydrates the video from Drive and retries only YouTube.
- **Disk full:** reduce `MAX_VIDEO_GB`, ensure the Volume is sized for the largest temporary file, and review failed-job retention.


### Automatic OKESON watermark

Every downloaded video is processed through FFmpeg before Google Drive upload. The primary OKESON emblem + wordmark is centered horizontally near the bottom edge, with its vertical margin calculated from video height (10% by default); on 1080×1920 footage this is about 192 px. The primary mark defaults to 60% of frame width and 14% opacity, with a dark soft shadow and fine light keyline for contrast. A separate faint tiled background remains at 7% opacity, 16% frame-width scale, and 1.2× relative spacing. Configure with `WATERMARK_POSITION=bottom-center`, `WATERMARK_OPACITY=0.14`, `WATERMARK_SCALE=0.60`, `WATERMARK_MARGIN=0.10`, `WATERMARK_TILE_OPACITY=0.07`, `WATERMARK_TILE_SCALE=0.16`, and `WATERMARK_GAP=1.2`. Remove legacy Railway variables `WATERMARK_CORNER_SCALE`, `WATERMARK_CORNER_OPACITY`, `WATERMARK_CORNER_MARGIN`, and any old `WATERMARK_SCALE`, `WATERMARK_OPACITY`, or position overrides before redeploying; environment variables override defaults. Video is encoded as H.264 (`veryfast`, CRF 20); audio is stream-copied. The logo is copied on first startup to `DATA_DIR/assets/okeson_watermark.png`, so mount a Railway Volume at `/app/data` to retain it and the SQLite queue across restarts. FFmpeg and FFprobe must be installed in the deployment image.


### V2.5.1 reliability hardening
- Publishing attempts are capped (`max_publish_attempts`, default 4); permanent authentication/scope and invalid-request errors fail immediately.
- Transient publishing failures retry after 10 minutes and do not consume the three-hour successful-publish interval. The cadence is measured from the last completed YouTube upload.
- Review-mode jobs remain `awaiting_approval` during startup recovery unless already approved.
- Analytics columns are migrated in the single schema-additions path.
- Source TikTok descriptions are passed into metadata generation.

YouTube API quota and unverified-project privacy restrictions are Google Cloud project policies, not worker bugs. Confirm the project's live quota and audit status in Google Cloud Console. The three-hour scheduler allows up to 8 starts per rolling 24 hours only if uploads complete quickly enough; quota may impose a lower practical ceiling.

### V2.5.2 global outage and manual retry hardening
- YouTube `quotaExceeded` and `uploadLimitExceeded` responses trigger a global publishing pause until shortly after the next UTC quota-reset boundary. The active job returns to `pending_upload`; its publish-attempt counter is decremented so the outage does not consume its retry budget.
- Transient network/server failures trigger a global 10-minute publishing pause, preventing every queued job from independently burning its retry cap during one outage.
- The scheduler exposes `publishing_paused` and `pause_until` in its slot-status response for dashboard visibility.
- Manual retry now detects an existing Drive checkpoint, resets `publish_attempts`, and returns the job to `pending_upload` rather than `queued`. Jobs in unapproved review mode return to `awaiting_approval`.
- Global YouTube daily-quota pauses resume at 00:05 America/Los_Angeles, accounting for Pacific daylight-saving time. Verify your project quota and applicable reset policy in Google Cloud Console.


### V2.5.4 publishing pause classification and dashboard visibility

- Global network pauses are now limited to actual transport exceptions (`ConnectionError`, `TimeoutError`, `socket.timeout`, `http.client.RemoteDisconnected`, and `httplib2.ServerNotFoundError`). Missing credentials, local file errors, and other non-transport exceptions follow the capped per-job retry policy.
- Daily YouTube quota pauses now target 00:05 in `America/Los_Angeles`, using `zoneinfo` so Pacific daylight-saving transitions are handled correctly.
- `userRateLimitExceeded` receives a 10-minute global pause rather than a daily quota pause.
- The publishing dashboard displays an explicit paused state, remaining pause countdown, resume timestamp, and pause reason.
- Added regression tests for exception classification, Pacific winter/summer reset timing, and pause-reason lifecycle.


### V2.5.4 hardening notes

- Final YouTube title/description sanitation is applied after generated and custom metadata are merged; `<` and `>` are replaced with safe angle glyphs. The internal job UUID is not appended to public descriptions.
- TikTok profile URLs are rejected; direct `/video/` links and supported short-video links are accepted, with `playlist_items=1` as a second guard. The former dead Drive-restoration branch was removed from the download worker; Drive-backed jobs are handled exclusively by the publishing queue.
- FFmpeg and FFprobe have bounded execution timeouts (`FFMPEG_TIMEOUT_SECONDS`, `FFPROBE_TIMEOUT_SECONDS`).
- Download and publish loops run independently, so a long YouTube upload does not block new downloads.
- Original TikTok descriptions are persisted separately from generated metadata, so a manual retry can clear and regenerate stale metadata without losing source context or custom overrides.
- `/api/config` returns only authentication state before login; Drive connection and queue details are returned only to authenticated sessions. `/health` remains a minimal Railway healthcheck.
- Docker entrypoint repairs `/app/data` ownership before dropping privileges to UID 10001. For non-Railway Docker deployments, keep `FORWARDED_ALLOW_IPS` restricted to the actual trusted proxy; do not use `*` on a directly reachable app.


### yt-dlp maintenance

TikTok extraction support changes frequently. The dependency has an upper version bound; review and update the `yt-dlp` requirement regularly, then redeploy after testing a sample download. Do not rely on an old pinned extractor indefinitely.


### V2.5.7 fixes

- A Google reconnect now resumes the paused job; jobs already stranded are repaired at startup.
- Uploads that may already have reached YouTube are held as `publish-unconfirmed` instead of being re-sent.
- `WATERMARK_OPACITY` now controls the logo, keyline and shadow. Use `1.0` for the previous bold look.
- `APP_ENV` defaults to production. Set `APP_ENV=development` explicitly for local runs.
- Login throttling uses `X-Real-IP` on Railway (override with `CLIENT_IP_HEADER`); wildcard forwarded-IP trust is removed.
- Published jobs are no longer pruned, and the dashboard can show older history.
