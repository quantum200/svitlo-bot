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
from services.stats import set_manual_daily_minutes
from services.telegram import send_dual_tg

router = APIRouter()


class PowerEvent(BaseModel):
    status: str
    secret: str


async def _close_active_outage(
    conn: sqlite3.Connection,
    cur: sqlite3.Cursor,
    now: datetime,
    manual_note_ru: str = "",
):
    cur.execute(
        "SELECT id, start_time FROM outages WHERE end_time IS NULL"
        " ORDER BY id DESC LIMIT 1"
    )
    active = cur.fetchone()
    if not active:
        return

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
        f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}{manual_note_ru}\n"
        f"Не было: {h} ч {m:02d} мин{next_ru}",
        f"🟢 <b>Світло з'явилося</b> о {now.strftime('%H:%M')}\n"
        f"Не було: {h} год {m:02d} хв{next_uk}",
    )


@router.post("/esp-ping")
async def esp_ping(token: str, boot: int = 0):
    if token != ESP_TOKEN:
        raise HTTPException(status_code=403, detail="Неверный token")

    now = datetime.now(TZ)
    state.last_esp_ping = now

    conn = sqlite3.connect(DB_PATH)
    try:
        await _close_active_outage(conn, conn.cursor(), now)
    finally:
        conn.close()

    return {"ok": True, "time": now.strftime("%H:%M:%S"), "boot": boot}


@router.post("/power")
async def power_event(event: PowerEvent):
    if event.secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")

    status = event.status.lower().strip()
    now = datetime.now(TZ)

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()

        if status == "off":
            cur.execute(
                "SELECT id FROM outages WHERE end_time IS NULL"
                " ORDER BY id DESC LIMIT 1"
            )
            if not cur.fetchone():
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
                    (now.isoformat(), msg_id),
                )
                conn.commit()

        elif status == "on":
            await _close_active_outage(conn, cur, now)
    finally:
        conn.close()

    return {"ok": True, "received": status}


@router.get("/force-on")
async def force_on(secret: str):
    if secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")

    now = datetime.now(TZ)
    conn = sqlite3.connect(DB_PATH)
    try:
        await _close_active_outage(
            conn, conn.cursor(), now, manual_note_ru=" (подтверждено вручную)"
        )
    finally:
        conn.close()

    return {"ok": True}


@router.get("/set-daily-minutes")
async def set_daily_minutes(secret: str, minutes: int):
    if secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")

    date_key, saved = set_manual_daily_minutes(minutes)
    if saved is None:
        return {"ok": True, "date": date_key, "mode": "auto"}

    h, m = divmod(saved, 60)
    return {
        "ok": True,
        "date": date_key,
        "minutes": saved,
        "formatted": f"{h} ч {m:02d} мин",
    }

@router.get("/set-outage-start")
async def set_outage_start(secret: str, time: str, date: str | None = None):
    if secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")

    now = datetime.now(TZ)
    try:
        h, m = map(int, time.strip().split(":"))
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
        if date:
            y, mo, d = map(int, date.strip().split("-"))
            start_dt = now.replace(
                year=y, month=mo, day=d, hour=h, minute=m, second=0, microsecond=0
            )
        else:
            start_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Формат: time=HH:MM (и опционально date=YYYY-MM-DD)",
        )

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM outages WHERE end_time IS NULL"
            " ORDER BY id DESC LIMIT 1"
        )
        active = cur.fetchone()
        if active:
            cur.execute(
                "UPDATE outages SET start_time = ? WHERE id = ?",
                (start_dt.isoformat(), active[0]),
            )
            action = "updated"
        else:
            cur.execute(
                "INSERT INTO outages (start_time, is_ecoflow, message_id)"
                " VALUES (?, 0, NULL)",
                (start_dt.isoformat(),),
            )
            action = "inserted"
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "action": action,
        "start_time": start_dt.isoformat(),
    }