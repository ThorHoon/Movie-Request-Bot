import os


def _int(name, default=0):
    try:
        return int(str(os.environ.get(name, default)).strip())
    except (TypeError, ValueError):
        return default


# ---- Credentials (set these in Render -> Environment) ----
API_ID = _int("API_ID")
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MONGO_URI = os.environ.get("MONGO_URI", "")
DB_NAME = os.environ.get("DB_NAME", "MovieRequestBot")
TMDB_API_KEY = os.environ.get("TMDB_API_KEY", "")

OWNER_ID = _int("OWNER_ID")
SOURCE_CHAT_ID = _int("SOURCE_CHAT_ID")      # channel where movies are posted
DUMP_CHANNEL_ID = _int("DUMP_CHANNEL_ID")    # private channel used for thumbnail swap
LOG_CHANNEL_ID = _int("LOG_CHANNEL_ID")      # optional, request alerts

# ---- Default settings (can be changed later with admin commands) ----
CUSTOM_WATERMARK = os.environ.get("CUSTOM_WATERMARK", "@MyChannel")
DEFAULT_CAPTION = os.environ.get(
    "DEFAULT_CAPTION",
    "🎬 <b>{title}</b>\n💿 <b>Quality:</b> {quality}\n\n{watermark}",
).replace("\\n", "\n")
GROUP_DELETE_TIME = _int("GROUP_DELETE_TIME", 300)
PM_DELETE_TIME = _int("PM_DELETE_TIME", 300)

# ---- Misc ----
PAGE_SIZE = 8
TMP_DIR = os.environ.get("TMP_DIR", "/tmp/moviebot")
# Telegram cannot change a thumbnail from a file_id, the file must be re-uploaded.
# Fallback re-upload uses Render bandwidth (download + upload). 0 = disabled (recommended on free plan).
THUMB_REUPLOAD_MAX_MB = _int("THUMB_REUPLOAD_MAX_MB", 0)

# Public streaming site (set PUBLIC_BASE_URL to your deployed HTTPS domain).
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
CHANNEL_NAME = os.environ.get("CHANNEL_NAME", "My Movie Channel").strip()
CHANNEL_USERNAME = os.environ.get("CHANNEL_USERNAME", "").strip().lstrip("@")
CHANNEL_URL = os.environ.get("CHANNEL_URL", "").strip()              # optional full link (private invite etc.)
BACKUP_CHANNEL_NAME = os.environ.get("BACKUP_CHANNEL_NAME", "Backup Channel").strip()
BACKUP_CHANNEL_URL = os.environ.get("BACKUP_CHANNEL_URL", "").strip()  # optional backup channel link
# Master switch: web streaming stays OFF unless STREAM_ENABLED=true AND PUBLIC_BASE_URL is set.
STREAM_ENABLED = os.environ.get("STREAM_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
STREAM_ACTIVE = bool(STREAM_ENABLED and os.environ.get("PUBLIC_BASE_URL", "").strip())
STREAM_TOKEN_HOURS = max(1, min(_int("STREAM_TOKEN_HOURS", 24), 168))
STREAM_MAX_CONCURRENT = max(1, min(_int("STREAM_MAX_CONCURRENT", 5), 30))
# Web streaming goes through the server (counts as Render outbound bandwidth).
# Hard monthly cap in GB so the free plan cannot be exhausted. 0 = unlimited.
STREAM_MONTHLY_LIMIT_GB = max(0, _int("STREAM_MONTHLY_LIMIT_GB", 3))


def validate_config():
    """Fail fast with actionable errors without printing secret values."""
    missing = []
    for name, value in (("API_ID", API_ID), ("API_HASH", API_HASH), ("BOT_TOKEN", BOT_TOKEN),
                        ("MONGO_URI", MONGO_URI), ("OWNER_ID", OWNER_ID),
                        ("SOURCE_CHAT_ID", SOURCE_CHAT_ID)):
        if not value:
            missing.append(name)
    if missing:
        raise RuntimeError("Missing required environment variables: " + ", ".join(missing))
    if PUBLIC_BASE_URL and not PUBLIC_BASE_URL.startswith("https://"):
        raise RuntimeError("PUBLIC_BASE_URL must use HTTPS so time-limited watch links are not sent over plaintext HTTP.")
