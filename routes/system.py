import sqlite3
from datetime import datetime
from fastapi import APIRouter
import state
from config import DB_PATH, DTEK_GROUP, TZ
from services.schedule import get_schedule_summary
from storage import load_schedule

router = APIRouter()


@router.get("/")
async def healthcheck():
  return {
      "status": "running",
      "group": DTEK_GROUP,
      "time_kyiv": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
      "last_esp_ping": (
          state.last_esp_ping.strftime("%Y-%m-%d %H:%M:%S")
          if state.last_esp_ping
          else None
      ),
      "alerts_source": "alerts.in.ua",
      "schedule_slots": load_schedule(),
  }


@router.get("/api/status")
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
        "since": state.last_esp_ping.isoformat() if state.last_esp_ping else None,
    }

  return {
      "power": power_data,
      "schedule": get_schedule_summary(now),
      "alert": {
          "active": state.last_alert_status == "AIR",
          "region": "Київ",
          "updatedAt": (
              state.alert_start_time.isoformat()
              if state.alert_start_time
              else now.isoformat()
          ),
      },
  }