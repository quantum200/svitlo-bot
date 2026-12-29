import asyncio
from dataclasses import dataclass
from datetime import datetime


@dataclass
class ActiveOutage:
    id: int
    start_time: datetime
    source: str = "esp"


@dataclass
class ScheduleRecord:
    date_key: str
    status: str
    slots: list[str]
    payload_hash: str


power_lock = asyncio.Lock()

active_outage: ActiveOutage | None = None
last_completed_outage_end: datetime | None = None
last_esp_ping: datetime | None = None
esp_seen: bool = False

last_alert_status: str | None = None
alert_start_time: datetime | None = None

schedules: dict[str, ScheduleRecord] = {}
sent_warnings: set[str] = set()
manual_daily_minutes: dict[str, int] = {}
