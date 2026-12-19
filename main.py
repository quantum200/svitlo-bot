import json
import re
import os
import sqlite3
from datetime import datetime
from datetime import timedelta
from zoneinfo import ZoneInfo
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi import HTTPException
from pydantic import BaseModel
from apscheduler.schedulers.asyncio import AsyncIOScheduler

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
CHAT_ID = os.getenv("CHAT_ID", "")
SECRET_KEY = os.getenv("SECRET_KEY", "my_secret_123")
ESP_TOKEN = os.getenv("ESP_TOKEN", "k9mP4xQ7vL2nR8wZ")
ESP_TIMEOUT_SECONDS = int(os.getenv("ESP_TIMEOUT_SECONDS", "60"))
ECOFLOW_WINDOW_MINUTES = int(os.getenv("ECOFLOW_WINDOW_MINUTES", "5"))
DTEK_GROUP = os.getenv("DTEK_GROUP", "46.1").strip()
YASNO_URL = (
    "https://app.yasno.ua/api/blackout-service/public/shutdowns/regions/25/dsos/902/planned-outages"
)
ALERTS_URL = "https://ubilling.net.ua/aerialalerts/"
TZ = ZoneInfo("Europe/Kyiv")
ALERTS_TOKEN = os.getenv("ALERTS_TOKEN", "")
ALERTS_REGION_UID = os.getenv("ALERTS_REGION_UID", "31")

app = FastAPI(title="Home Power Monitor Bot")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
scheduler = AsyncIOScheduler(timezone=TZ)
DB_PATH = "power.db"
SCHEDULE_PATH = "schedule.json"

# Состояние в памяти
last_alert_status: str | None = None
alert_start_time: datetime | None = None
last_esp_ping: datetime | None = None
sent_warnings: set[str] = set()
sent_schedules: dict[str, str] = {}  # { "2026-12-12": "status|slots" }


async def fetch_kdvizh_threat() -> str | None:
  try:
    async with httpx.AsyncClient(timeout=10) as client:
      resp = await client.get("https://t.me/s/k_dvizh")
      if resp.status_code != 200:
        return None
      html = resp.text
  except Exception as e:
    print("[KDVIZH ERROR]", e)
    return None

  # Берём последние 5 постов канала
  posts = re.findall(
      r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>',
      html,
      re.DOTALL,
  )[-5:]

  # Ищем с самого свежего поста назад
  for raw in reversed(posts):
    text = re.sub(r"<[^>]+>", " ", raw).lower()
    if "балістик" in text:
      return "🔴 Красный уровень — баллистика"
    if "міг-31" in text or "кинджал" in text:
      return "🔴 Красный уровень — МиГ-31К"
    if "червона" in text or "ракетн" in text:
      return "🔴 Красный уровень — ракетная угроза"
    if "жовта" in text or "дронов" in text or "бпла" in text or "шахед" in text:
      return "🟡 Жёлтый уровень — БпЛА"
  return None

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
      json.dump({}, f, ensure_ascii=False, indent=2)


def load_schedule(date_str: str | None = None) -> list[str]:
  if not os.path.exists(SCHEDULE_PATH):
    return []
  with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
    try:
      data = json.load(f)
    except Exception:
      return []
  if not isinstance(data, dict):
    return []
  if not date_str:
    date_str = datetime.now(TZ).strftime("%Y-%m-%d")
  return data.get(date_str, [])


def save_schedule(slots: list[str], date_str: str | None = None):
  data = {}
  if os.path.exists(SCHEDULE_PATH):
    with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
      try:
        loaded = json.load(f)
        if isinstance(loaded, dict):
          data = loaded
      except Exception:
        data = {}
  if not date_str:
    date_str = datetime.now(TZ).strftime("%Y-%m-%d")
  data[date_str] = slots
  with open(SCHEDULE_PATH, "w", encoding="utf-8") as f:
    json.dump(data, f, ensure_ascii=False, indent=2)


# === РАБОТА С TELEGRAM API ===
async def send_tg(text: str) -> int | None:
  if not BOT_TOKEN or not CHAT_ID:
    print("[WARN] Не заполнены BOT_TOKEN или CHAT_ID")
    return None
  url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
  async with httpx.AsyncClient(timeout=15) as client:
    resp = await client.post(
        url,
        json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"},
    )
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
    await client.post(
        url,
        json={
            "chat_id": CHAT_ID,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
        },
    )


# === МОДУЛЬ 1: УРОКНИ ТРЕВОГИ (alerts.in.ua v3 / ubilling.net.ua) ===
ALERT_TYPES_MAP = {
    "air_raid": "Воздушная тревога",
    "artillery_shelling": "Угроза артобстрела",
    "urban_fights": "Уличные бои",
    "chemical": "Химическая угроза",
    "nuclear": "Ядерная угроза",
}

async def fetch_kyiv_alert_state() -> str | None:
  if ALERTS_TOKEN:
    url = "https://api.alerts.in.ua/v1/alerts/active.json"
    headers = {"Authorization": f"Bearer {ALERTS_TOKEN}"}
    try:
      async with httpx.AsyncClient(timeout=10) as client:
        resp = await client.get(url, headers=headers)
        if resp.status_code == 200:
          data = resp.json()
          alerts = data.get("alerts", [])
          kyiv_alerts = [
              a for a in alerts
              if str(a.get("location_uid")) == str(ALERTS_REGION_UID)
          ]
          if not kyiv_alerts:
            return None
          details = [
              ALERT_TYPES_MAP.get(a.get("alert_type"), a.get("alert_type", "Тревога"))
              for a in kyiv_alerts
          ]
          return ", ".join(details)
        else:
          print(f"[ALERTS.IN.UA HTTP {resp.status_code}]", resp.text[:200])
    except Exception as e:
      print("[ALERTS.IN.UA ERROR]", e)

  # Запасной вариант (ubilling.net.ua)
  try:
    async with httpx.AsyncClient(timeout=10) as client:
      resp = await client.get(ALERTS_URL)
      if resp.status_code != 200:
        return None
      data = resp.json()
  except Exception as e:
    print("[UBILLING ERROR]", e)
    return None

  states = data.get("states") or {}
  kyiv = states.get("м. Київ") or states.get("Київ")
  if not isinstance(kyiv, dict):
    return None
  return "Воздушная тревога" if bool(kyiv.get("alertnow", False)) else None


def _format_duration(total_mins: int) -> str:
  h, m = divmod(max(total_mins, 0), 60)
  if h > 0:
    return f"{h} ч {m:02d} мин"
  return f"{m} мин"


async def check_air_raid_alert():
  global last_alert_status, alert_start_time
  current_alert_info = await fetch_kyiv_alert_state()
  current_status = "AIR" if current_alert_info else "NONE"

  if last_alert_status is None:
    last_alert_status = current_status
    if current_alert_info:
      alert_start_time = datetime.now(TZ)
    return

  if current_status != last_alert_status:
    now = datetime.now(TZ)
    now_str = now.strftime("%H:%M")
    if current_status == "AIR":
      alert_start_time = now
      threat = await fetch_kdvizh_threat()
      if threat:
        await send_tg(f"🚨 <b>Воздушная тревога!</b> ({now_str})\n{threat}")
      else:
        await send_tg(f"🚨 <b>{current_alert_info}!</b> ({now_str})")
    else:
      if alert_start_time:
        total_mins = int((now - alert_start_time).total_seconds() // 60)
        dur_str = _format_duration(total_mins)
        await send_tg(
            f"✅ <b>Отбой воздушной тревоги</b> ({now_str}, длилась {dur_str})"
        )
        alert_start_time = None
      else:
        await send_tg(f"✅ <b>Отбой воздушной тревоги</b> ({now_str})")
    last_alert_status = current_status


@app.get("/alert-test")
async def test_air_raid_alert():
  is_alert = await fetch_kyiv_alert_state()
  threat = await fetch_kdvizh_threat()

  status_text = f"🚨 ТРЕВОГА ({is_alert})" if is_alert else "✅ Сейчас тихо"
  threat_text = threat if threat else "в последних 5 постах @k_dvizh угроз нет"

  await send_tg(
      f"🧪 <b>Проверка модуля тревог:</b>\n"
      f"API: {status_text}\n"
      f"@k_dvizh: {threat_text}"
  )
  return {"ok": True, "kyiv_alert_now": is_alert, "kdvizh_threat": threat}


# === МОДУЛЬ 2: АВТО-ГРАФИКИ ДТЕК / YASNO (ГРУППА 46.1) ===
def _mins_to_hhmm(val) -> str:
  if isinstance(val, str) and ":" in val:
    return val[:5]
  mins = int(val)
  h, m = divmod(mins, 60)
  return f"{h:02d}:{m:02d}"


def _hhmm_to_mins(t_str: str, is_end: bool = False) -> int:
  h, m = map(int, t_str.strip().split(":"))
  if is_end and h == 0 and m == 0:
    return 24 * 60
  return h * 60 + m


def _extract_definite_slots(day_data: dict) -> list[str]:
  slots = []
  for item in day_data.get("slots", []):
    if str(item.get("type", "")).lower() == "definite":
      start = _mins_to_hhmm(item["start"])
      end = _mins_to_hhmm(item["end"])
      slots.append(f"{start}-{end}")
  return slots


def _format_schedule_msg(
    title: str, date_str: str, status: str, slots: list[str]
) -> str:
  header = (
      f"📅 <b>{title}</b> ({date_str})\nГруппа <b>{DTEK_GROUP}</b> (ДТЕК Киев)\n"
  )
  if status == "EmergencyShutdowns":
    return (
        header + "\n⚠️ <b>Экстренные отключения!</b> Графики временно не"
        " действуют."
    )
  if not slots:
    return header + "\n✅ Плановых отключений не ожидается."
  lines = [f"• {s.replace('-', ' – ')}" for s in slots]
  return header + "\n<b>Отключения:</b>\n" + "\n".join(lines)


def get_expected_power_on_text(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = _hhmm_to_mins(start_s, is_end=False)
    e_min = _hhmm_to_mins(end_s, is_end=True)
    if (s_min - 20) <= now_mins < e_min:
      return f"\nПо графику должны дать в <b>{end_s.strip()}</b>"
  return "\n<i>(Вне графика)</i>"


def get_next_outage_text(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = _hhmm_to_mins(start_s, is_end=False)
    if s_min > now_mins:
      return (
          f"\nСледующее отключение по графику: <b>{start_s.strip()} –"
          f" {end_s.strip()}</b>"
      )
  return "\nСегодня плановых отключений больше нет"


async def fetch_yasno_schedule(force_send: bool = False) -> dict:
  try:
    async with httpx.AsyncClient(timeout=15) as client:
      resp = await client.get(YASNO_URL)
      if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
      data = resp.json()
  except Exception as e:
    print("[YASNO ERROR]", e)
    return {"ok": False, "error": str(e)}

  group_data = data.get(DTEK_GROUP)
  if not group_data:
    return {
        "ok": False,
        "error": f"Группа {DTEK_GROUP} не найдена в ответе API",
    }

  today_obj = group_data.get("today") or {}
  tomorrow_obj = group_data.get("tomorrow") or {}

  today_slots = _extract_definite_slots(today_obj)
  today_status = today_obj.get("status", "")
  today_date = str(
      today_obj.get("date", datetime.now(TZ).strftime("%Y-%m-%d"))
  )[:10]

  if today_status != "EmergencyShutdowns":
    save_schedule(today_slots, today_date)

  today_val = f"{today_status}|{','.join(today_slots)}"
  if force_send:
    await send_tg(
        _format_schedule_msg(
            "График на сегодня", today_date, today_status, today_slots
        )
    )
  elif today_date in sent_schedules and sent_schedules[today_date] != today_val:
    await send_tg(
        _format_schedule_msg(
            "Обновился график на сегодня", today_date, today_status, today_slots
        )
    )
  sent_schedules[today_date] = today_val

  tomorrow_status = tomorrow_obj.get("status", "")
  tomorrow_slots = _extract_definite_slots(tomorrow_obj)
  tomorrow_date = str(tomorrow_obj.get("date", ""))[:10]

  if (
      tomorrow_status
      and tomorrow_status != "WaitingForSchedule"
      and tomorrow_date
  ):
    if tomorrow_status != "EmergencyShutdowns":
      save_schedule(tomorrow_slots, tomorrow_date)

    tomorrow_val = f"{tomorrow_status}|{','.join(tomorrow_slots)}"
    is_new = tomorrow_date not in sent_schedules
    is_changed = (not is_new) and (
        sent_schedules[tomorrow_date] != tomorrow_val
    )

    if force_send or is_new or is_changed:
      title = "Обновился график на завтра" if is_changed else "График на завтра"
      await send_tg(
          _format_schedule_msg(
              title, tomorrow_date, tomorrow_status, tomorrow_slots
          )
      )
    sent_schedules[tomorrow_date] = tomorrow_val

  return {
      "ok": True,
      "group": DTEK_GROUP,
      "today": {"date": today_date, "status": today_status, "slots": today_slots},
      "tomorrow": {
          "date": tomorrow_date,
          "status": tomorrow_status,
          "slots": tomorrow_slots,
      },
  }


# === МОДУЛЬ 3: ПРЕДУПРЕЖДЕНИЕ ЗА 15 МИНУТ ДО ГРАФИКА ===
async def check_schedule_warning():
  now = datetime.now(TZ)
  target_dt = now + timedelta(minutes=15)
  target_time = target_dt.strftime("%H:%M")
  target_date = target_dt.strftime("%Y-%m-%d")

  slots = load_schedule(target_date)
  for slot in slots:
    if "-" not in slot:
      continue
    start_str, end_str = [part.strip() for part in slot.split("-", 1)]
    warn_key = f"{target_date}_{start_str}"

    if start_str == target_time and warn_key not in sent_warnings:
      sent_warnings.add(warn_key)
      await send_tg(
          f"⚡ <b>Через 15 минут плановое отключение</b>\n"
          f"По графику (группа {DTEK_GROUP}): с {start_str} до {end_str}"
      )


# === МОДУЛЬ 4: МОНИТОРИНГ СВЕТА ЧЕРЕЗ WEMOS D1 MINI (ESP8266) ===
@app.post("/esp-ping")
async def esp_ping(token: str, boot: int = 0):
  global last_esp_ping
  if token != ESP_TOKEN:
    raise HTTPException(status_code=403, detail="Неверный token")

  now = datetime.now(TZ)
  had_previous_ping = last_esp_ping is not None
  last_esp_ping = now

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT id, start_time, is_ecoflow, message_id FROM outages WHERE"
      " end_time IS NULL ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()

  if active:
    outage_id, start_str, is_ecoflow, msg_id = active
    start_dt = datetime.fromisoformat(start_str)
    elapsed_minutes = (now - start_dt).total_seconds() / 60

    if is_ecoflow == 0:
      if elapsed_minutes <= ECOFLOW_WINDOW_MINUTES:
        cur.execute(
            "UPDATE outages SET is_ecoflow = 1 WHERE id = ?", (outage_id,)
        )
        conn.commit()
        expected_text = get_expected_power_on_text(start_dt)
        updated_text = (
            f"🔴 <b>Свет пропал</b> в {start_dt.strftime('%H:%M')} (питание от"
            f" EcoFlow){expected_text}"
        )
        if msg_id:
          await edit_tg(msg_id, updated_text)
        else:
          await send_tg(updated_text)
      else:
        cur.execute(
            "UPDATE outages SET end_time = ? WHERE id = ?",
            (now.isoformat(), outage_id),
        )
        conn.commit()
        total_mins = int((now - start_dt).total_seconds() // 60)
        h, m = divmod(total_mins, 60)
        next_text = get_next_outage_text(now)
        await send_tg(
            f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
            f"Не было: {h} ч {m:02d} мин{next_text}"
        )
    elif is_ecoflow == 1 and boot == 1:
      cur.execute(
          "UPDATE outages SET end_time = ? WHERE id = ?",
          (now.isoformat(), outage_id),
      )
      conn.commit()
      total_mins = int((now - start_dt).total_seconds() // 60)
      h, m = divmod(total_mins, 60)
      next_text = get_next_outage_text(now)
      await send_tg(
          f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
          f"Не было: {h} ч {m:02d} мин{next_text}"
      )
  elif boot == 1 and had_previous_ping:
    expected_text = get_expected_power_on_text(now)
    msg_id = await send_tg(
        f"🔴 <b>Свет пропал</b> в {now.strftime('%H:%M')} (питание от"
        f" EcoFlow){expected_text}"
    )
    cur.execute(
        (
            "INSERT INTO outages (start_time, is_ecoflow, message_id) VALUES (?,",
            " 1, ?)",
        ),
        (now.isoformat(), msg_id),
    )
    conn.commit()

  conn.close()
  return {"ok": True, "time": now.strftime("%H:%M:%S"), "boot": boot}


async def check_esp_timeout():
  if last_esp_ping is None:
    return

  now = datetime.now(TZ)
  elapsed = (now - last_esp_ping).total_seconds()
  if elapsed < ESP_TIMEOUT_SECONDS:
    return

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()
  if not active:
    outage_start = last_esp_ping
    expected_text = get_expected_power_on_text(outage_start)
    msg_id = await send_tg(
        f"🔴 <b>Свет пропал</b> в"
        f" {outage_start.strftime('%H:%M')}{expected_text}"
    )
    cur.execute(
        "INSERT INTO outages (start_time, is_ecoflow, message_id) VALUES (?, 0,"
        " ?)",
        (outage_start.isoformat(), msg_id),
    )
    conn.commit()
  conn.close()


# === ПРИЁМ СИГНАЛОВ ОТ IPHONE И РУЧНОЕ УПРАВЛЕНИЕ ===
class PowerEvent(BaseModel):
  status: str  # "off" или "on"
  secret: str


class ScheduleUpdate(BaseModel):
  slots: list[str]
  secret: str


@app.get("/")
async def healthcheck():
  return {
      "status": "running",
      "group": DTEK_GROUP,
      "time_kyiv": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
      "last_esp_ping": (
          last_esp_ping.strftime("%Y-%m-%d %H:%M:%S") if last_esp_ping else None
      ),
      "alerts_source": "ubilling.net.ua",
      "schedule_slots": load_schedule(),
  }

def _get_schedule_summary(now: datetime) -> dict:
  now_mins = now.hour * 60 + now.minute
  today_slots = load_schedule(now.strftime("%Y-%m-%d"))

  for slot in today_slots:
    if "-" not in slot:
      continue
    start_s, end_s = [part.strip() for part in slot.split("-", 1)]
    s_min = _hhmm_to_mins(start_s, is_end=False)
    e_min = _hhmm_to_mins(end_s, is_end=True)
    if s_min <= now_mins < e_min:
      return {
          "group": DTEK_GROUP,
          "nextEvent": "power_on",
          "nextEventTime": start_s,
          "untilTime": end_s,
      }
    if s_min > now_mins:
      return {
          "group": DTEK_GROUP,
          "nextEvent": "outage",
          "nextEventTime": start_s,
          "untilTime": end_s,
      }

  tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
  tomorrow_slots = load_schedule(tomorrow_str)
  for slot in tomorrow_slots:
    if "-" not in slot:
      continue
    start_s, end_s = [part.strip() for part in slot.split("-", 1)]
    return {
        "group": DTEK_GROUP,
        "nextEvent": "outage",
        "nextEventTime": start_s,
        "untilTime": end_s,
    }

  return {
      "group": DTEK_GROUP,
      "nextEvent": "outage",
      "nextEventTime": "—",
      "untilTime": "—",
  }


@app.get("/api/status")
async def get_dashboard_status():
  now = datetime.now(TZ)

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute(
      "SELECT start_time, is_ecoflow FROM outages WHERE end_time IS NULL"
      " ORDER BY id DESC LIMIT 1"
  )
  active = cur.fetchone()
  conn.close()

  if active:
    start_str, is_ecoflow = active
    power_data = {
        "source": "ecoflow" if is_ecoflow == 1 else "off",
        "isOnline": False,
        "since": start_str,
    }
  else:
    power_data = {
        "source": "grid",
        "isOnline": True,
        "since": last_esp_ping.isoformat() if last_esp_ping else None,
    }

  return {
      "power": power_data,
      "schedule": _get_schedule_summary(now),
      "alert": {
          "active": last_alert_status == "AIR",
          "region": "Київ",
          "updatedAt": (
              alert_start_time.isoformat()
              if alert_start_time
              else now.isoformat()
          ),
      },
  }


@app.get("/dtek-check")
async def trigger_dtek_check():
  return await fetch_yasno_schedule(force_send=True)


@app.post("/schedule")
async def update_schedule(data: ScheduleUpdate):
  if data.secret != SECRET_KEY:
    raise HTTPException(status_code=403, detail="Неверный secret")
  save_schedule(data.slots)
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
    cur.execute(
        "SELECT id, start_time, is_ecoflow FROM outages WHERE end_time IS"
        " NULL ORDER BY id DESC LIMIT 1"
    )
    active = cur.fetchone()
    if not active:
      expected_text = get_expected_power_on_text(now)
      msg_id = await send_tg(
          f"🔴 <b>Свет пропал</b> в {now.strftime('%H:%M')}{expected_text}"
      )
      cur.execute(
          "INSERT INTO outages (start_time, is_ecoflow, message_id) VALUES (?, 0,"
          " ?)",
          (now_str, msg_id),
      )
      conn.commit()
    else:
      outage_id, start_str, is_ecoflow = active
      if is_ecoflow == 1:
        start_dt = datetime.fromisoformat(start_str)
        cur.execute(
            "UPDATE outages SET end_time = ? WHERE id = ?",
            (now_str, outage_id),
        )
        conn.commit()
        total_mins = int((now - start_dt).total_seconds() // 60)
        h, m = divmod(total_mins, 60)
        next_text = get_next_outage_text(now)
        await send_tg(
            f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
            f"Не было: {h} ч {m:02d} мин{next_text}"
        )

  elif status == "on":
    cur.execute(
        "SELECT id, start_time, is_ecoflow, message_id FROM outages WHERE"
        " end_time IS NULL ORDER BY id DESC LIMIT 1"
    )
    active = cur.fetchone()
    if active:
      outage_id, start_str, is_ecoflow, msg_id = active
      start_dt = datetime.fromisoformat(start_str)
      elapsed_minutes = (now - start_dt).total_seconds() / 60

      if is_ecoflow == 0 and elapsed_minutes <= ECOFLOW_WINDOW_MINUTES:
        cur.execute(
            "UPDATE outages SET is_ecoflow = 1 WHERE id = ?", (outage_id,)
        )
        conn.commit()
        expected_text = get_expected_power_on_text(start_dt)
        updated_text = (
            f"🔴 <b>Свет пропал</b> в {start_dt.strftime('%H:%M')} (питание от"
            f" EcoFlow){expected_text}"
        )
        if msg_id:
          await edit_tg(msg_id, updated_text)
        else:
          await send_tg(updated_text)
      else:
        cur.execute(
            "UPDATE outages SET end_time = ? WHERE id = ?",
            (now_str, outage_id),
        )
        conn.commit()
        total_mins = int((now - start_dt).total_seconds() // 60)
        h, m = divmod(total_mins, 60)
        next_text = get_next_outage_text(now)
        await send_tg(
            f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}\n"
            f"Не было: {h} ч {m:02d} мин{next_text}"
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
  cur.execute(
      "SELECT id, start_time FROM outages WHERE end_time IS NULL ORDER BY id"
      " DESC LIMIT 1"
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
    next_text = get_next_outage_text(now)
    await send_tg(
        f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}"
        " (подтверждено вручную)\n"
        f"Не было: {h} ч {m:02d} мин{next_text}"
    )
  conn.close()
  return {"ok": True}


# === ДНЕВНАЯ СТАТИСТИКА ===
def _calc_scheduled_minutes(slots: list[str]) -> int:
  total = 0
  for slot in slots:
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = _hhmm_to_mins(start_s, is_end=False)
    e_min = _hhmm_to_mins(end_s, is_end=True)
    if e_min > s_min:
      total += e_min - s_min
  return total


def build_daily_report() -> str:
  now = datetime.now(TZ)
  day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
  total_sec = 0

  conn = sqlite3.connect(DB_PATH)
  cur = conn.cursor()
  cur.execute("SELECT start_time, end_time FROM outages")
  rows = cur.fetchall()
  conn.close()

  for start_str, end_str in rows:
    start = datetime.fromisoformat(start_str)
    end = datetime.fromisoformat(end_str) if end_str else now

    if end <= day_start:
      continue
    if start < day_start:
      start = day_start

    total_sec += int((end - start).total_seconds())

  h, rem = divmod(total_sec, 3600)
  m, s = divmod(rem, 60)

  sched_mins = _calc_scheduled_minutes(load_schedule(now.strftime("%Y-%m-%d")))
  sh, sm = divmod(sched_mins, 60)

  date_str = now.strftime("%d.%m.%Y")
  return (
      f"📊 <b>Итоги дня ({date_str}):</b>\n"
      f"• Реально без света: <b>{h} ч {m:02d} мин {s:02d} сек</b>\n"
      f"• По графику (группа {DTEK_GROUP}): <b>{sh} ч {sm:02d} мин</b>"
  )


async def send_daily_report():
  await send_tg(build_daily_report())


@app.get("/stats-day")
async def trigger_daily_stats():
  await send_daily_report()
  return {"sent": True}


# === НЕДЕЛЬНАЯ СТАТИСТИКА ===
def build_weekly_report() -> str:
  now = datetime.now(TZ)
  monday = (now - timedelta(days=now.weekday())).replace(
      hour=0, minute=0, second=0, microsecond=0
  )
  days_names = [
      "Понедельник",
      "Вторник",
      "Среда",
      "Четверг",
      "Пятница",
      "Суббота",
      "Воскресенье",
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
      next_midnight = (curr + timedelta(days=1)).replace(
          hour=0, minute=0, second=0, microsecond=0
      )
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
  scheduler.add_job(send_daily_report, "cron", hour=23, minute=58)
  scheduler.add_job(send_weekly_report, "cron", day_of_week="sun", hour=23, minute=59)
  scheduler.add_job(check_air_raid_alert, "interval", seconds=30)
  scheduler.add_job(check_schedule_warning, "interval", minutes=1)
  scheduler.add_job(fetch_yasno_schedule, "interval", minutes=15)
  scheduler.add_job(check_esp_timeout, "interval", seconds=15)
  scheduler.start()
  await fetch_yasno_schedule(force_send=False)


if __name__ == "__main__":
  import uvicorn

  uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)