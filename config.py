import hmac
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _normalize_database_url(raw_url: str) -> str:
    url = raw_url.strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("CHAT_ID", "").strip()
HOUSE_CHAT_ID = os.getenv("HOUSE_CHAT_ID", "").strip()

SECRET_KEY = os.getenv("SECRET_KEY", "").strip()
ESP_TOKEN = os.getenv("ESP_TOKEN", "").strip()
ESP_TIMEOUT_SECONDS = max(15, int(os.getenv("ESP_TIMEOUT_SECONDS", "60")))
FALSE_OUTAGE_MAX_SECONDS = max(0, int(os.getenv("FALSE_OUTAGE_MAX_SECONDS", "180")))

DATABASE_URL = _normalize_database_url(os.getenv("DATABASE_URL", ""))
DB_PATH = str(BASE_DIR / "power.db")

DTEK_GROUP = os.getenv("DTEK_GROUP", "46.1").strip()
DTEK_REGION = os.getenv("DTEK_REGION", "kyiv").strip().lower()
DTEK_REGION_LABEL_RU = os.getenv("DTEK_REGION_LABEL_RU", "ДТЕК Киев").strip()
DTEK_REGION_LABEL_UK = os.getenv("DTEK_REGION_LABEL_UK", "ДТЕК Київ").strip()

DTEK_GITHUB_REPO = os.getenv(
    "DTEK_GITHUB_REPO",
    "uapowerguardkit/outage-data-ua",
).strip().strip("/")
DTEK_GITHUB_BRANCH = os.getenv("DTEK_GITHUB_BRANCH", "main").strip()
DTEK_REPO_RAW_BASE = os.getenv(
    "DTEK_REPO_RAW_BASE",
    f"https://raw.githubusercontent.com/{DTEK_GITHUB_REPO}/{DTEK_GITHUB_BRANCH}",
).rstrip("/")
DTEK_JSON_URL = f"{DTEK_REPO_RAW_BASE}/data/{DTEK_REGION}.json"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "").strip()

ALERTS_URL = "https://ubilling.net.ua/aerialalerts/"
ALERTS_TOKEN = os.getenv("ALERTS_TOKEN", "").strip()
ALERTS_REGION_UID = os.getenv("ALERTS_REGION_UID", "31").strip()
ALERT_REGION_NAME = os.getenv("ALERT_REGION_NAME", "Київ").strip()
ALERT_THREAT_CHANNELS = [
    ch.strip().lstrip("@")
    for ch in os.getenv("ALERT_THREAT_CHANNELS", "kyivoperat,k_dvizh").split(",")
    if re.fullmatch(r"[A-Za-z0-9_]{3,64}", ch.strip().lstrip("@"))
]

TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Kyiv").strip())

ALERT_TYPES_MAP = {
    "air_raid": "Воздушная тревога",
    "artillery_shelling": "Угроза артобстрела",
    "urban_fights": "Уличные бои",
    "chemical": "Химическая угроза",
    "nuclear": "Ядерная угроза",
}


def verify_secret(candidate: str | None) -> bool:
    if not SECRET_KEY or not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), SECRET_KEY)


def verify_esp_token(candidate: str | None) -> bool:
    if not ESP_TOKEN or not candidate:
        return False
    return hmac.compare_digest(candidate.strip(), ESP_TOKEN)
