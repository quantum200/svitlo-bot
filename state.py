from datetime import datetime

last_alert_status: str | None = None
alert_start_time: datetime | None = None
last_esp_ping: datetime | None = None
sent_warnings: set[str] = set()
sent_schedules: dict[str, str] = {}