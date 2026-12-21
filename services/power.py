import sqlite3
from datetime import datetime
import state
from config import DB_PATH, ESP_TIMEOUT_SECONDS, TZ
from services.schedule import (
    get_expected_power_on_text,
    get_expected_power_on_text_uk,
)
from services.telegram import send_dual_tg


def get_power_on_duration_texts(cur, now: datetime) -> tuple[str, str]:
  cur.execute(
      "SELECT end_time FROM outages WHERE end_time IS NOT NULL ORDER BY id DESC"
      " LIMIT 1"
  )
  last = cur.fetchone()
  if not last or not last[0]:
    return "", ""
  last_end = datetime.fromisoformat(last[0])
  total_mins = int((now - last_end).total_seconds() // 60)
  if total_mins < 0:
    return "", ""
  h, m = divmod(total_mins, 60)
  return f"\nСвет был: {h} ч {m:02d} мин", f"\nСвітло було: {h} год {m:02d} хв"


async def check_esp_timeout():
  if state.last_esp_ping is None:
    return

  now = datetime.now(TZ)
  elapsed = (now - state.last_esp_ping).total_seconds()
  if elapsed < ESP_TIMEOUT_SECONDS:
    return

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()
  if not active:
    outage_start = state.last_esp_ping
    was_on_ru, was_on_uk = get_power_on_duration_texts(cur, outage_start)
    expected_ru = get_expected_power_on_text(outage_start)
    expected_uk = get_expected_power_on_text_uk(outage_start)
    msg_id = await send_dual_tg(
        f"🔴 <b>Свет пропал</b> в {outage_start.strftime('%H:%M')}"
        f"{was_on_ru}{expected_ru}",
        f"🔴 <b>Світло зникло</b> о {outage_start.strftime('%H:%M')}"
        f"{was_on_uk}{expected_uk}",
    )
    cur.execute(
        "INSERT INTO outages (start_time, is_ecoflow, message_id) VALUES (?, 0, ?)",
        (outage_start.isoformat(), msg_id),
    )
    conn.commit()
  conn.close()