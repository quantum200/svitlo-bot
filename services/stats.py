import sqlite3
from datetime import datetime
from config import DB_PATH, DTEK_GROUP, TZ
from services.schedule import hhmm_to_mins
from services.telegram import send_dual_tg
from storage import load_schedule

_manual_daily_minutes: dict[str, int] = {}


def set_manual_daily_minutes(minutes: int | None) -> tuple[str, int | None]:
  today_key = datetime.now(TZ).strftime("%Y-%m-%d")
  if minutes is None or minutes < 0:
    _manual_daily_minutes.pop(today_key, None)
    return today_key, None
  _manual_daily_minutes[today_key] = minutes
  return today_key, minutes


def _calc_scheduled_minutes(slots: list[str]) -> int:
  total = 0
  for slot in slots:
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = hhmm_to_mins(start_s, is_end=False)
    e_min = hhmm_to_mins(end_s, is_end=True)
    if e_min > s_min:
      total += e_min - s_min
  return total


def _get_daily_stats_data():
  now = datetime.now(TZ)
  today_key = now.strftime("%Y-%m-%d")

  if today_key in _manual_daily_minutes:
    h, m = divmod(_manual_daily_minutes[today_key], 60)
    s = 0
  else:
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

  sched_mins = _calc_scheduled_minutes(load_schedule(today_key))
  sh, sm = divmod(sched_mins, 60)
  return now.strftime("%d.%m.%Y"), h, m, s, sh, sm


def build_daily_report() -> str:
  date_str, h, m, s, sh, sm = _get_daily_stats_data()
  return (
      f"📊 <b>Итоги дня ({date_str}):</b>\n"
      f"• Реально без света: <b>{h} ч {m:02d} мин</b>\n"
      f"• По графику (группа {DTEK_GROUP}): <b>{sh} ч {sm:02d} мин</b>"
  )


def build_daily_report_uk() -> str:
  date_str, h, m, s, sh, sm = _get_daily_stats_data()
  return (
      f"📊 <b>Підсумки дня ({date_str}):</b>\n"
      f"• Фактично без світла: <b>{h} год {m:02d} хв</b>\n"
      f"• За графіком (група {DTEK_GROUP}): <b>{sh} год {sm:02d} хв</b>"
  )


async def send_daily_report():
  await send_dual_tg(build_daily_report(), build_daily_report_uk())