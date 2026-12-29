import json
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
SAMPLES_DIR = ROOT / "samples"
CACHE_DIR = DATA_DIR / "extract_cache"
DB_PATH = Path(os.environ.get("AP_DB_PATH", DATA_DIR / "ap.db"))

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
_primary = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_MODELS = [_primary, "gemini-3.5-flash" if _primary != "gemini-3.5-flash" else "gemini-3.5-flash-lite"]
GEMINI_TIMEOUT = float(os.environ.get("GEMINI_TIMEOUT", "40"))
# cosmetic delay between stages so the live run view is watchable (ms)
PACE_MS = int(os.environ.get("PACE_MS", "450"))
# set USE_LLM=0 to force the rule-based path (useful for demos without network)
USE_LLM = os.environ.get("USE_LLM", "1") != "0" and bool(GEMINI_API_KEY)


def load_master() -> dict:
    return json.loads((DATA_DIR / "master.json").read_text(encoding="utf-8"))


def load_pos() -> dict:
    return json.loads((DATA_DIR / "pos.json").read_text(encoding="utf-8"))


