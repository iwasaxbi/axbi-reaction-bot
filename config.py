import os
from dotenv import load_dotenv

load_dotenv()


def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (ValueError, TypeError):
        return default


def _parse_int_set(value: str) -> set[int]:
    result = set()
    for part in str(value or "").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            result.add(int(part))
    return result


# --- Core Environment Variables (Set on Render) ---
BOT_TOKEN: str = os.getenv("BOT_TOKEN", "").strip()
MONGO_URI: str = os.getenv("MONGO_URI", "").strip()
OWNER_ID: int = _parse_int(os.getenv("OWNER_ID", "0"))
MAIN_CHANNEL_URL: str = os.getenv("MAIN_CHANNEL_URL", "https://t.me/AXBI_Official").strip()
PORT: int = _parse_int(os.getenv("PORT", "8080"), default=8080)

# Dedicated DB name to isolate data if sharing a MongoDB cluster
DB_NAME: str = os.getenv("DB_NAME", "axbi_reaction_bot").strip()

# Optional extra admins via comma-separated IDs (e.g. "12345,67890")
ADMIN_IDS: set[int] = _parse_int_set(os.getenv("ADMIN_IDS", ""))
if OWNER_ID:
    ADMIN_IDS.add(OWNER_ID)

# --- Auto-Reaction Settings ---
DEFAULT_EMOJIS: list[str] = [
    "🔥", "❤️", "❤️‍🔥", "🥰", "🍾", "🤩", "💯",
    "😈", "🤝", "👌", "👍", "🆒", "😁", "🌭",
]

# Legacy fallback delay constants (kept for compatibility)
CHANNEL_DELAY_MIN: int = 5    # seconds
CHANNEL_DELAY_MAX: int = 45   # seconds

# Coordinated Wave-Based Channel Reaction Timing
WAVE1_MAX_BOTS: int = 2       # First 1–2 bots react in Wave 1
WAVE1_DELAY_MIN: int = 120    # 2 minutes
WAVE1_DELAY_MAX: int = 180    # 3 minutes
WAVE2_DELAY_MIN: int = 540    # 9 minutes (remaining bots)
WAVE2_DELAY_MAX: int = 720    # 12 minutes

# --- Multi-Bot Clone Settings ---
MAX_USER_CLONES: int = 5  # Public users; Owner & Admins have unlimited slots

# --- Fallback Media (Used only if the RAM photo pool is empty) ---
FALLBACK_PHOTO: str = os.getenv(
    "FALLBACK_PHOTO",
    "https://telegra.ph/file/9d38415241432844b4875.jpg",
).strip()


def is_admin(user_id: int) -> bool:
    """Return True if user_id is the Owner or a configured Admin."""
    return user_id == OWNER_ID or user_id in ADMIN_IDS


def validate_config() -> None:
    """Fail fast on startup if critical environment variables are missing."""
    missing = []
    if not BOT_TOKEN:
        missing.append("BOT_TOKEN")
    if not MONGO_URI:
        missing.append("MONGO_URI")
    if not OWNER_ID:
        missing.append("OWNER_ID")
    if missing:
        raise RuntimeError(f"Missing required environment variables: {', '.join(missing)}")
