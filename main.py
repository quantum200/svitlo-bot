import json
import os
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from apscheduler.schedulers.asyncio import AsyncIOScheduler

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
SECRET_KEY = os.getenv("SECRET_KEY", "my_secret_123")
ECOFLOW_WINDOW_MINUTES = int(os.getenv("ECOFLOW_WINDOW_MINUTES", "5"))
ALERTS_TOKEN = os.getenv("ALERTS_TOKEN", "").strip()
ALERTS_REGION_UID = os.getenv("ALERTS_REGION_UID", "31").strip()  # 31 = Киев
TZ = ZoneInfo("Europe/Kyiv")

app = FastAPI(title="Home Power Monitor Bot")
scheduler = AsyncIOScheduler(timezone=TZ)
DB_PATH = "power.db"
SCHEDULE_PATH = "schedule.json"

# Состояние в памяти для тревог и напоминаний
last_alert_status: str | None = None
sent_warnings: set[str] = set()


# === БАЗА ДАННЫХ И ФАЙЛ ГРАФИКА ===
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS outages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            start_time TEXT NOT NULL,
            end_time TEXT,
            is_ecoflow INTEGER DEFAULT 0,
            message_id INTEGER
        )
    """)
    conn.commit()
    conn.close()


def init_schedule():
    if not os.path.exists(SCHEDULE_PATH):
        with open(SCHEDULE_PATH, "w", encoding="utf-8") as f:
            json.dump({"slots": []}, f, ensure_ascii=False, indent=2)


def load_schedule() -> list[str]:
    if not os.path.exists(SCHEDULE_PATH):
        return []
    with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("slots", [])


# === РАБОТА С TELEGRAM API ===
async def send_tg(text: str) -> int | None:
    if not BOT_TOKEN or not CHAT_ID:
        print("[WARN] Не заполнены BOT_TOKEN или CHAT_ID в файле .env")
        return None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(url, json={
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML"
        })
        data = resp.json()
        if data.get("ok"):
            return data["result"]["message_id"]
        print("[TG ERROR]", data)
        return None


async def edit_tg(message_id: int, text: str):
    if not BOT_TOKEN or not CHAT_ID or not message_id:
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
    async with httpx.AsyncClient(timeout=15) as client:
        await client.post(url, json={
            "chat_id": CHAT_ID,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML"
        })


# === МОДУЛЬ 1: ТРЕВОГИ (alerts.in.ua) ===
async def check_air_raid_alert():
    global last_alert_status
    if not ALERTS_TOKEN:
        return

    url = f"https://api.alerts.in.ua/v1/iot/active_air_raid_alerts/{ALERTS_REGION_UID}.json"
    headers = {"Authorization": f"Bearer {ALERTS_TOKEN}"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return
            current = resp.text.strip().strip('"')  # "A" (тревога), "P" (частично), "N" (нет)
    except Exception as e:
        print("[ALERTS ERROR]", e)
        return

    # При первом запуске просто запоминаем текущий статус, чтобы не спамить
    if last_alert_status is None:
        last_alert_status = current
        return

    if current != last_alert_status:
        now_str = datetime.now(TZ).strftime("%H:%M")
        if current in ("A", "P") and last_alert_status == "N":
            await send_tg(f"🚨 <b>Воздушная тревога!</b> ({now_str})")
        elif current == "N" and last_alert_status in ("A", "P"):
            await send_tg(f"✅ <b>Отбой воздушной тревоги</b> ({now_str})")
        last_alert_status = current


# === МОДУЛЬ 2: ПРЕДУПРЕЖДЕНИЕ ЗА 15 МИНУТ ДО ГРАФИКА ===
async def check_schedule_warning():
    now = datetime.now(TZ)
    target_time = (now + timedelta(minutes=15)).strftime("%H:%M")
    today_str = now.strftime("%Y-%m-%d")

    slots = load_schedule()
    for slot in slots:
        # Ожидаем формат "HH:MM-HH:MM", например "14:00-18:00"
        if "-" not in slot:
            continue
        start_str, end_str = [part.strip() for part in slot.split("-", 1)]
        warn_key = f"{today_str}_{start_str}"

        if start_str == target_time and warn_key not in sent_warnings:
            sent_warnings.add(warn_key)
            await send_tg(
                f"⚡ <b>Через 15 минут плановое отключение</b>\n"
                f"По графику: с {start_str} до {end_str}"
            )


# === ПРИЁМ СИГНАЛОВ ОТ IPHONE ===
class PowerEvent(BaseModel):
    status: str  # "off" или "on"
    secret: str


class ScheduleUpdate(BaseModel):
    slots: list[str]  # Например: ["09:00-13:00", "18:00-22:00"]
    secret: str


@app.get("/")
async def healthcheck():
    return {
        "status": "running",
        "time_kyiv": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "alerts_enabled": bool(ALERTS_TOKEN),
        "schedule_slots": load_schedule()
    }


@app.post("/schedule")
async def update_schedule(data: ScheduleUpdate):
    if data.secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")
    with open(SCHEDULE_PATH, "w", encoding="utf-8") as f:
        json.dump({"slots": data.slots}, f, ensure_ascii=False, indent=2)
    return {"ok": True, "slots": data.slots}


@app.post("/power")
async def power_event(event: PowerEvent):
    if event.secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")

    status = event.status.lower().strip()
    now = datetime.now(TZ)
    now_str = now.isoformat()

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    if status == "off":
        cur.execute("SELECT id, is_ecoflow FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1")
        active = cur.fetchone()
        if not active:
            msg_id = await send_tg(f"🔴 <b>Свет пропал</b> в {now.strftime('%H:%M')}")
            cur.execute(
                "INSERT INTO outages (start_time, is_ecoflow, message_id) VALUES (?, 0, ?)",
                (now_str, msg_id)
            )
            conn.commit()

    elif status == "on":
        cur.execute(
            "SELECT id, start_time, is_ecoflow, message_id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
        )
        active = cur.fetchone()
        if active:
            outage_id, start_str, is_ecoflow, msg_id = active
            start_dt = datetime.fromisoformat(start_str)
            elapsed_minutes = (now - start_dt).total_seconds() / 60

            if is_ecoflow == 0 and elapsed_minutes <= ECOFLOW_WINDOW_MINUTES:
                cur.execute("UPDATE outages SET is_ecoflow = 1 WHERE id = ?", (outage_id,))
                conn.commit()
                updated_text = f"🔴 <b>Свет пропал</b> в {start_dt.strftime('%H:%M')} (питание от EcoFlow)"
                if msg_id:
                    await edit_tg(msg_id, updated_text)
                else:
                    await send_tg(updated_text)
            else:
                cur.execute("UPDATE outages SET end_time = ? WHERE id = ?", (now_str, outage_id))
                conn.commit()
                total_mins = int((now - start_dt).total_seconds() // 60)
                h, m = divmod(total_mins, 60)
                await send_tg(
                    f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
                    f"Не было: {h} ч {m:02d} мин"
                )

    conn.close()
    return {"ok": True, "received": status}


@app.get("/force-on")
async def force_on(secret: str):
    if secret != SECRET_KEY:
        raise HTTPException(status_code=403, detail="Неверный secret")
    now = datetime.now(TZ)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, start_time FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1")
    active = cur.fetchone()
    if active:
        outage_id, start_str = active
        start_dt = datetime.fromisoformat(start_str)
        cur.execute("UPDATE outages SET end_time = ? WHERE id = ?", (now.isoformat(), outage_id))
        conn.commit()
        total_mins = int((now - start_dt).total_seconds() // 60)
        h, m = divmod(total_mins, 60)
        await send_tg(f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')} (подтверждено вручную)\nНе было: {h} ч {m:02d} мин")
    conn.close()
    return {"ok": True}


# === НЕДЕЛЬНАЯ СТАТИСТИКА ===
def build_weekly_report() -> str:
    now = datetime.now(TZ)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    days_names = [
        "Понедельник", "Вторник", "Среда", "Четверг",
        "Пятница", "Суббота", "Воскресенье"
    ]
    daily_seconds = [0] * 7

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT start_time, end_time FROM outages")
    rows = cur.fetchall()
    conn.close()

    for start_str, end_str in rows:
        start = datetime.fromisoformat(start_str)
        end = datetime.fromisoformat(end_str) if end_str else now

        if end <= monday:
            continue
        if start < monday:
            start = monday

        curr = start
        while curr < end:
            next_midnight = (curr + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            chunk_end = min(end, next_midnight)
            day_idx = (curr.date() - monday.date()).days
            if 0 <= day_idx < 7:
                daily_seconds[day_idx] += int((chunk_end - curr).total_seconds())
            curr = chunk_end

    lines = ["<b>Итоги недели (Пн–Вс):</b>"]
    total_sec = 0
    for i, sec in enumerate(daily_seconds):
        total_sec += sec
        h, rem = divmod(sec // 60, 60)
        lines.append(f"{days_names[i]}: {h} ч {rem:02d} мин")

    th, tm = divmod(total_sec // 60, 60)
    lines.append(f"\n<b>Итого без света: {th} ч {tm:02d} мин</b>")
    return "\n".join(lines)


async def send_weekly_report():
    report = build_weekly_report()
    await send_tg(report)


@app.get("/stats")
async def trigger_stats():
    await send_weekly_report()
    return {"sent": True}


@app.on_event("startup")
async def startup_event():
    init_db()
    init_schedule()
    scheduler.add_job(send_weekly_report, "cron", day_of_week="sun", hour=23, minute=59)
    scheduler.add_job(check_air_raid_alert, "interval", seconds=30)
    scheduler.add_job(check_schedule_warning, "interval", minutes=1)
    scheduler.start()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)