"""Runtime settings. Override any of them with environment variables."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("JT_DATA_DIR", ROOT / "data"))
DB_PATH = Path(os.environ.get("JT_DB", DATA_DIR / "jobs.db"))
WEB_DIR = ROOT / "web"

# Crawl politeness. One request at a time per host, never faster than
# MIN_GAP seconds, plus random jitter. The UA says plainly what we are.
USER_AGENT = os.environ.get(
    "JT_USER_AGENT", "PersonalJobTracker/0.1 (single-user personal job alerts; low rate)"
)
ROBOTS_TOKEN = "PersonalJobTracker"
MIN_GAP = float(os.environ.get("JT_MIN_GAP", "5"))
JITTER = float(os.environ.get("JT_JITTER", "3"))
TIMEOUT = float(os.environ.get("JT_TIMEOUT", "30"))

# Safety valve: at most this many detail pages per crawl run.
MAX_FETCH_PER_RUN = int(os.environ.get("JT_MAX_FETCH", "1500"))
# A job missing from the listing this many runs in a row is marked closed.
MISSES_TO_CLOSE = int(os.environ.get("JT_MISSES_TO_CLOSE", "2"))
# After being blocked (429 / captcha), leave the source alone this long.
COOLDOWN_HOURS = int(os.environ.get("JT_COOLDOWN_HOURS", "24"))

HOST = os.environ.get("JT_HOST", "127.0.0.1")
PORT = int(os.environ.get("JT_PORT", "8087"))


# Primary/standby: data/ROLE holds "primary" or "standby" (missing file = primary, for development).
ROLE_FILE = DATA_DIR / "ROLE"


def role() -> str:
    try:
        return ROLE_FILE.read_text(encoding="utf-8").strip() or "primary"
    except FileNotFoundError:
        return "primary"
