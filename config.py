import os
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
HOUSE_CHAT_ID = os.getenv("HOUSE_CHAT_ID", "")
SECRET_KEY = os.getenv("SECRET_KEY", "my_secret_123")
ESP_TOKEN = os.getenv("ESP_TOKEN", "k9mP4xQ7vL2nR8wZ")
ESP_TIMEOUT_SECONDS = int(os.getenv("ESP_TIMEOUT_SECONDS", "60"))
ECOFLOW_WINDOW_MINUTES = int(os.getenv("ECOFLOW_WINDOW_MINUTES", "5"))
DTEK_GROUP = os.getenv("DTEK_GROUP", "46.1").strip()
YASNO_URL = (
    "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/25/dsos/902/planned-outages"
)
ALERTS_URL = "https://ubilling.net.ua/aerialalerts/"
ALERTS_TOKEN = os.getenv("ALERTS_TOKEN", "")
ALERTS_REGION_UID = os.getenv("ALERTS_REGION_UID", "31")
TZ = ZoneInfo("Europe/Kyiv")
DB_PATH = "power.db"
SCHEDULE_PATH = "schedule.json"

ALERT_TYPES_MAP = {
    "air_raid": "Воздушная тревога",
    "artillery_shelling": "Угроза артобстрела",
    "urban_fights": "Уличные бои",
    "chemical": "Химическая угроза",
    "nuclear": "Ядерная угроза",
}