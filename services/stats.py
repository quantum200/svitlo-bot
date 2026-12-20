import sqlite3
from datetime import datetime, timedelta
from config import DB_PATH, DTEK_GROUP, TZ
from services.schedule import hhmm_to_mins
from services.telegram import send_dual_tg
from storage import load_schedule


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
  return now.strftime("%d.%m.%Y"), h, m, s, sh, sm


def build_daily_report() -> str:
  date_str, h, m, s, sh, sm = _get_daily_stats_data()
  return (
      f"📊 <b>Итоги дня ({date_str}):</b>\n"
      f"• Реально без света: <b>{h} ч {m:02d} мин {s:02d} сек</b>\n"
      f"• По графику (группа {DTEK_GROUP}): <b>{sh} ч {sm:02d} мин</b>"
  )


def build_daily_report_uk() -> str:
  date_str, h, m, s, sh, sm = _get_daily_stats_data()
  return (
      f"📊 <b>Підсумки дня ({date_str}):</b>\n"
      f"• Фактично без світла: <b>{h} год {m:02d} хв {s:02d} сек</b>\n"
      f"• За графіком (група {DTEK_GROUP}): <b>{sh} год {sm:02d} хв</b>"
  )


async def send_daily_report():
  await send_dual_tg(build_daily_report(), build_daily_report_uk())


def _get_weekly_seconds() -> list[int]:
  now = datetime.now(TZ)
  monday = (now - timedelta(days=now.weekday())).replace(
      hour=0, minute=0, second=0, microsecond=0
  )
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

  return daily_seconds


def build_weekly_report() -> str:
  daily_seconds = _get_weekly_seconds()
  days_names = [
      "Понедельник",
      "Вторник",
      "Среда",
      "Четверг",
      "Пятница",
      "Суббота",
      "Воскресенье",
  ]
  lines = ["<b>Итоги недели (Пн–Вс):</b>"]
  total_sec = 0
  for i, sec in enumerate(daily_seconds):
    total_sec += sec
    h, rem = divmod(sec // 60, 60)
    lines.append(f"{days_names[i]}: {h} ч {rem:02d} мин")

  th, tm = divmod(total_sec // 60, 60)
  lines.append(f"\n<b>Итого без света: {th} ч {tm:02d} мин</b>")
  return "\n".join(lines)


def build_weekly_report_uk() -> str:
  daily_seconds = _get_weekly_seconds()
  days_names = [
      "Понеділок",
      "Вівторок",
      "Середа",
      "Четвер",
      "П'ятниця",
      "Субота",
      "Неділя",
  ]
  lines = ["<b>Підсумки тижня (Пн–Нд):</b>"]
  total_sec = 0
  for i, sec in enumerate(daily_seconds):
    total_sec += sec
    h, rem = divmod(sec // 60, 60)
    lines.append(f"{days_names[i]}: {h} год {rem:02d} хв")

  th, tm = divmod(total_sec // 60, 60)
  lines.append(f"\n<b>Разом без світла: {th} год {tm:02d} хв</b>")
  return "\n".join(lines)


async def send_weekly_report():
  await send_dual_tg(build_weekly_report(), build_weekly_report_uk())