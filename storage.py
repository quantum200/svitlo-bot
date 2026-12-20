import json
import os
import sqlite3
from datetime import datetime
from config import DB_PATH, SCHEDULE_PATH, TZ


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