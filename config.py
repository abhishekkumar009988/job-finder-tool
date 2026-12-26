"""Central configuration for job-finder-tool.

All secrets, personal profile data, resume paths and runtime state are read from
environment variables (or a gitignored local ``.env`` file). No credentials,
user names or absolute personal paths are hardcoded in this repository.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent


def _load_dotenv(path: Path = BASE / ".env") -> None:
    """Minimal .env loader (existing process environment always wins)."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int, lo: int = 0, hi: int | None = None) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        value = default
    if hi is not None:
        value = min(max(value, lo), hi)
    return max(value, lo)


def env_path(name: str, default: Path | None = None) -> Path | None:
    raw = os.environ.get(name, "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return default


# Runtime state (queues, dedupe state, caches, logs) stays OUTSIDE git.
DATA_DIR = env_path("DATA_DIR")
if DATA_DIR is None:
    local_app_data = os.environ.get("LOCALAPPDATA")
    fallback = Path(local_app_data) / "JobFeed" if local_app_data else Path.home() / ".jobfeed"
    DATA_DIR = fallback
DATA_DIR.mkdir(parents=True, exist_ok=True)

# Optional legacy local files (gitignored) are supported for smooth migration.
PROFILE_FILE = env_path("PROFILE_PATH", BASE / "_my_profile.json")
RESUME_FILE = env_path("RESUME_PDF_PATH")
TELEGRAM_LEGACY_CONFIG = BASE / ".telegram_config.json"
SMTP_LEGACY_CONFIG = BASE / "_email_config.json"

DAILY_MAIL_CAP = env_int("DAILY_MAIL_CAP", 200, lo=1, hi=200)
TELEGRAM_DAILY_CAP = env_int("TELEGRAM_DAILY_CAP", 200, lo=1, hi=2000)
MAIL_DRY_RUN = env_bool("MAIL_DRY_RUN", True)
MAIL_AUTOMATION_ENABLED = env_bool("MAIL_AUTOMATION_ENABLED", False)
SEND_DELAY_SECONDS = env_int("MAIL_SEND_DELAY_SECONDS", 20, lo=0, hi=300)


def _legacy_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def telegram_config() -> tuple[str, str]:
    """Return (bot_token, chat_id) from env, falling back to local legacy JSON."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if token and chat_id:
        return token, chat_id
    legacy = _legacy_json(TELEGRAM_LEGACY_CONFIG)
    return token or str(legacy.get("token", "")).strip(), chat_id or str(legacy.get("chat_id", "")).strip()


def smtp_config() -> dict:
    """Return SMTP settings from env, falling back to local legacy JSON."""
    legacy = _legacy_json(SMTP_LEGACY_CONFIG)
    sender = os.environ.get("SMTP_USER", "").strip() or str(legacy.get("sender_email", "")).strip()
    password = os.environ.get("SMTP_APP_PASSWORD", "").strip() or str(legacy.get("app_password", "")).strip()
    return {
        "sender_email": sender,
        "app_password": password,
        "smtp_server": os.environ.get("SMTP_HOST", "").strip() or str(legacy.get("smtp_server", "smtp.gmail.com")).strip(),
        "smtp_port": env_int("SMTP_PORT", int(legacy.get("smtp_port", 465) or 465)),
        "configured": bool(sender and password),
    }


def resolve_resume() -> Path | None:
    """Return the configured resume PDF if it exists, else None."""
    if RESUME_FILE is not None and RESUME_FILE.is_file():
        return RESUME_FILE
    return None
