from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data")).resolve()
DOWNLOAD_DIR = DATA_DIR / "downloads"
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "jobs.sqlite3")).resolve()
CLIENT_SECRET_FILE = Path(os.getenv("GOOGLE_CLIENT_SECRET_FILE", DATA_DIR / "client_secret.json")).resolve()
GOOGLE_CLIENT_SECRET_JSON = os.getenv("GOOGLE_CLIENT_SECRET_JSON", "").strip()
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
TOKEN_FILE = Path(os.getenv("GOOGLE_TOKEN_FILE", DATA_DIR / "google_token.enc")).resolve()
YOUTUBE_TOKEN_FILE = Path(os.getenv("YOUTUBE_TOKEN_FILE", DATA_DIR / "youtube_token.enc")).resolve()
APP_NAME = "ClipVault"
APP_PASSWORD = os.getenv("APP_PASSWORD", "")
SESSION_SECRET = os.getenv("SESSION_SECRET", "")
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
GOOGLE_DRIVE_FOLDER_ID = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
MAX_VIDEO_GB = max(0.1, float(os.getenv("MAX_VIDEO_GB", "5")))
MAX_CONCURRENT_DOWNLOADS = 1  # SQLite single-worker deployment; do not scale replicas.
JOB_RETENTION_DAYS = max(1, int(os.getenv("JOB_RETENTION_DAYS", "14")))
WORKER_POLL_SECONDS = max(1, float(os.getenv("WORKER_POLL_SECONDS", "3")))
MAX_JOB_ATTEMPTS = max(1, int(os.getenv("MAX_JOB_ATTEMPTS", "4")))
RETRY_BASE_SECONDS = max(2, int(os.getenv("RETRY_BASE_SECONDS", "30")))
MAX_UPLOAD_RETRIES = max(1, int(os.getenv("MAX_UPLOAD_RETRIES", "5")))
FFMPEG_TIMEOUT_SECONDS = max(60, int(os.getenv("FFMPEG_TIMEOUT_SECONDS", "1800")))
FFPROBE_TIMEOUT_SECONDS = max(15, int(os.getenv("FFPROBE_TIMEOUT_SECONDS", "60")))
FFMPEG_THREADS = min(4, max(1, int(os.getenv("FFMPEG_THREADS", "2"))))
WATERMARK_CRF = min(23, max(16, int(os.getenv("WATERMARK_CRF", "18"))))

# Secure by default: only an explicit APP_ENV=development relaxes these checks.
IS_PRODUCTION = os.getenv("APP_ENV", "production").strip().lower() != "development"
# Header the hosting edge overwrites with the real client address (Railway: X-Real-IP).
CLIENT_IP_HEADER = os.getenv("CLIENT_IP_HEADER", "x-real-ip" if os.getenv("RAILWAY_ENVIRONMENT_ID") else "").strip().lower()

if IS_PRODUCTION and len(APP_PASSWORD) < 16:
    raise RuntimeError("APP_PASSWORD is required in production and must be at least 16 characters.")

if not SESSION_SECRET or len(SESSION_SECRET) < 32:
    if IS_PRODUCTION:
        raise RuntimeError("SESSION_SECRET is required in production and must be at least 32 characters.")
    SESSION_SECRET = SESSION_SECRET or "local-development-only-change-this-secret"

DATA_DIR.mkdir(parents=True, exist_ok=True)
DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)

# Watermark configuration. WATERMARK_* controls the prominent brand mark;
# the faint repeated texture has separate TILE_* controls.
WATERMARK_ENABLED = os.getenv("WATERMARK_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
WATERMARK_POSITION = os.getenv("WATERMARK_POSITION", "bottom-center").strip().lower()
if WATERMARK_POSITION not in {"bottom-center"}:
    raise RuntimeError("WATERMARK_POSITION currently supports only bottom-center.")
WATERMARK_OPACITY = min(1.0, max(0.0, float(os.getenv("WATERMARK_OPACITY", "0.14"))))
WATERMARK_SCALE = min(0.85, max(0.10, float(os.getenv("WATERMARK_SCALE", "0.60"))))
WATERMARK_MARGIN = min(0.30, max(0.02, float(os.getenv("WATERMARK_MARGIN", "0.10"))))
WATERMARK_TILE_OPACITY = min(1.0, max(0.0, float(os.getenv("WATERMARK_TILE_OPACITY", "0.07"))))
WATERMARK_TILE_SCALE = min(0.5, max(0.03, float(os.getenv("WATERMARK_TILE_SCALE", "0.16"))))
WATERMARK_GAP = min(4.0, max(0.1, float(os.getenv("WATERMARK_GAP", "1.2"))))
WATERMARK_CORNER_ENABLED = os.getenv("WATERMARK_CORNER_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
WATERMARK_ASSET_DIR = DATA_DIR / "assets"
WATERMARK_ASSET_DIR.mkdir(parents=True, exist_ok=True)
_DEFAULT_WATERMARK = BASE_DIR / "app" / "assets" / "okeson_watermark.png"
_persisted_watermark = WATERMARK_ASSET_DIR / "okeson_watermark.png"
if not _persisted_watermark.exists() and _DEFAULT_WATERMARK.exists():
    import shutil
    shutil.copy2(_DEFAULT_WATERMARK, _persisted_watermark)
WATERMARK_LOGO_PATH = Path(os.getenv("WATERMARK_LOGO_PATH", str(_persisted_watermark))).resolve()

# YouTube publishing defaults and DeepSeek-assisted metadata generation.
YOUTUBE_CATEGORY_ID = os.getenv("YOUTUBE_CATEGORY_ID", "22")
YOUTUBE_TITLE_PREFIX = os.getenv("YOUTUBE_TITLE_PREFIX", "").strip()
YOUTUBE_DEFAULT_TAGS = [x.strip() for x in os.getenv("YOUTUBE_DEFAULT_TAGS", "").split(",") if x.strip()]
YOUTUBE_DESCRIPTION_TEMPLATE = os.getenv("YOUTUBE_DESCRIPTION_TEMPLATE", "{title}\n\n{source_description}\n\nSubscribe for more videos.").replace("\\n", "\n").strip()
# DeepSeek V4.1 Flash API. The canonical model identifier is deepseek-flash.
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-flash").strip() or "deepseek-flash"
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEEPSEEK_TIMEOUT_SECONDS = max(10, int(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "45")))
# Google resumable upload chunk size: 8 or 16 MiB; 16 MiB reduces request count.
YOUTUBE_CHUNK_SIZE_MB = int(os.getenv("YOUTUBE_CHUNK_SIZE_MB", "16"))
if YOUTUBE_CHUNK_SIZE_MB not in {8, 16}:
    raise RuntimeError("YOUTUBE_CHUNK_SIZE_MB must be 8 or 16.")
YOUTUBE_CHUNK_SIZE = YOUTUBE_CHUNK_SIZE_MB * 1024 * 1024

# Global minimum interval between YouTube publish starts.
YOUTUBE_PUBLISH_INTERVAL_SECONDS = max(3600, int(os.getenv("YOUTUBE_PUBLISH_INTERVAL_HOURS", "3")) * 3600)
