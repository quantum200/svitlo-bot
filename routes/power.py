import sqlite3
from datetime import datetime
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
import state
from config import DB_PATH, ESP_TOKEN, SECRET_KEY, TZ
from services.power import get_power_on_duration_texts
from services.schedule import (
    get_expected_power_on_text,
    get_expected_power_on_text_uk,
    get_next_outage_text,
    get_next_outage_text_uk,
)
from services.telegram import send_dual_tg

router = APIRouter()


class PowerEvent(BaseModel):
  status: str
  secret: str


@router.post("/esp-ping")
async def esp_ping(token: str, boot: int = 0):
  if token != ESP_TOKEN:
    raise HTTPException(status_code=403, detail="Неверный token")

  now = datetime.now(TZ)
  state.last_esp_ping = now

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT id, start_time FROM outages WHERE end_time IS NULL"
      " ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()

  if active:
    outage_id, start_str = active
    start_dt = datetime.fromisoformat(start_str)
    cur.execute(
        "UPDATE outages SET end_time = ? WHERE id = ?",
        (now.isoformat(), outage_id),
    )
    conn.commit()
    total_mins = int((now - start_dt).total_seconds() // 60)
    h, m = divmod(total_mins, 60)
    next_ru = get_next_outage_text(now)
    next_uk = get_next_outage_text_uk(now)
    await send_dual_tg(
        f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
        f"Не было: {h} ч {m:02d} мин{next_ru}",
        f"🟢 <b>Світло з'явилося</b> о {now.strftime('%H:%M')}\n"
        f"Не було: {h} год {m:02d} хв{next_uk}",
    )

  conn.close()
  return {"ok": True, "time": now.strftime("%H:%M:%S"), "boot": boot}


@router.post("/power")
async def power_event(event: PowerEvent):
  if event.secret != SECRET_KEY:
    raise HTTPException(status_code=403, detail="Неверный secret")

  status = event.status.lower().strip()
  now = datetime.now(TZ)
  now_str = now.isoformat()

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()

  if status == "off":
    cur.execute(
        "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
    )
    active = cur.fetchone()
    if not active:
      was_on_ru, was_on_uk = get_power_on_duration_texts(cur, now)
      expected_ru = get_expected_power_on_text(now)
      expected_uk = get_expected_power_on_text_uk(now)
      msg_id = await send_dual_tg(
          f"🔴 <b>Свет пропал</b> в {now.strftime('%H:%M')}"
          f"{was_on_ru}{expected_ru}",
          f"🔴 <b>Світло зникло</b> о {now.strftime('%H:%M')}"
          f"{was_on_uk}{expected_uk}",
      )
      cur.execute(
          "INSERT INTO outages (start_time, is_ecoflow, message_id)"
          " VALUES (?, 0, ?)",
          (now_str, msg_id),
      )
      conn.commit()

  elif status == "on":
    cur.execute(
        "SELECT id, start_time FROM outages WHERE end_time IS NULL"
        " ORDER BY id DESC LIMIT 1"
    )
    active = cur.fetchone()
    if active:
      outage_id, start_str = active
      start_dt = datetime.fromisoformat(start_str)
      cur.execute(
          "UPDATE outages SET end_time = ? WHERE id = ?",
          (now_str, outage_id),
      )
      conn.commit()
      total_mins = int((now - start_dt).total_seconds() // 60)
      h, m = divmod(total_mins, 60)
      next_ru = get_next_outage_text(now)
      next_uk = get_next_outage_text_uk(now)
      await send_dual_tg(
          f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
          f"Не было: {h} ч {m:02d} мин{next_ru}",
          f"🟢 <b>Світло з'явилося</b> о {now.strftime('%H:%M')}\n"
          f"Не було: {h} год {m:02d} хв{next_uk}",
      )

  conn.close()
  return {"ok": True, "received": status}


@router.get("/force-on")
async def force_on(secret: str):
  if secret != SECRET_KEY:
    raise HTTPException(status_code=403, detail="Неверный secret")
  now = datetime.now(TZ)
  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT id, start_time FROM outages WHERE end_time IS NULL"
      " ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()
  if active:
    outage_id, start_str = active
    start_dt = datetime.fromisoformat(start_str)
    cur.execute(
        "UPDATE outages SET end_time = ? WHERE id = ?",
        (now.isoformat(), outage_id),
    )
    conn.commit()
    total_mins = int((now - start_dt).total_seconds() // 60)
    h, m = divmod(total_mins, 60)
    next_ru = get_next_outage_text(now)
    next_uk = get_next_outage_text_uk(now)
    await send_dual_tg(
        f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}"
        " (подтверждено вручную)\n"
        f"Не было: {h} ч {m:02d} мин{next_ru}",
        f"🟢 <b>Світло з'явилося</b> о {now.strftime('%H:%M')}\n"
        f"Не було: {h} год {m:02d} хв{next_uk}",
    )
  conn.close()
  return {"ok": True}