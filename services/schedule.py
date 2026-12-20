from datetime import datetime, timedelta
import httpx
import state
from config import DTEK_GROUP, HOUSE_CHAT_ID, TZ, YASNO_URL
from services.schedule_image import format_uk_date, generate_schedule_image
from services.telegram import send_dual_tg, send_tg, send_tg_photo
from storage import load_schedule, save_schedule


def mins_to_hhmm(val) -> str:
  if isinstance(val, str) and ":" in val:
    return val[:5]
  mins = int(val)
  h, m = divmod(mins, 60)
  return f"{h:02d}:{m:02d}"


def hhmm_to_mins(t_str: str, is_end: bool = False) -> int:
  h, m = map(int, t_str.strip().split(":"))
  if is_end and h == 0 and m == 0:
    return 24 * 60
  return h * 60 + m


def _extract_definite_slots(day_data: dict) -> list[str]:
  slots = []
  for item in day_data.get("slots", []):
    if str(item.get("type", "")).lower() == "definite":
      start = mins_to_hhmm(item["start"])
      end = mins_to_hhmm(item["end"])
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
        header
        + "\n⚠️ <b>Экстренные отключения!</b> Графики временно не действуют."
    )
  if not slots:
    return header + "\n✅ Плановых отключений не ожидается."
  lines = [f"• {s.replace('-', ' – ')}" for s in slots]
  return header + "\n<b>Отключения:</b>\n" + "\n".join(lines)


def _format_schedule_caption_uk(
    title: str, date_str: str, status: str, slots: list[str]
) -> str:
  uk_date = format_uk_date(date_str)
  header = f"📅 <b>{title}</b> ({uk_date})\nГрупа <b>{DTEK_GROUP}</b> (ДТЕК Київ)\n"
  if status == "EmergencyShutdowns":
    return (
        header
        + "\n⚠️ <b>Екстрені відключення!</b> Графіки тимчасово не діють."
    )
  if not slots:
    return header + "\n✅ Планових відключень не очікується."
  lines = [f"• {s.replace('-', ' – ')}" for s in slots]
  return header + "\n<b>Відключення:</b>\n" + "\n".join(lines)


async def _send_house_schedule(
    title_uk: str, date_str: str, status: str, slots: list[str]
):
  if not HOUSE_CHAT_ID:
    return
  caption = _format_schedule_caption_uk(title_uk, date_str, status, slots)
  if status == "EmergencyShutdowns":
    await send_tg(caption, chat_id=HOUSE_CHAT_ID)
  else:
    img_bytes = generate_schedule_image(date_str, slots, title_uk, lang="uk")
    await send_tg_photo(img_bytes, caption, chat_id=HOUSE_CHAT_ID)


def get_expected_power_on_text(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = hhmm_to_mins(start_s, is_end=False)
    e_min = hhmm_to_mins(end_s, is_end=True)
    if (s_min - 20) <= now_mins < e_min:
      return f"\nПо графику должны дать в <b>{end_s.strip()}</b>"
  return "\n<i>(Вне графика)</i>"


def get_expected_power_on_text_uk(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = hhmm_to_mins(start_s, is_end=False)
    e_min = hhmm_to_mins(end_s, is_end=True)
    if (s_min - 20) <= now_mins < e_min:
      return f"\nЗа графіком мають увімкнути о <b>{end_s.strip()}</b>"
  return "\n<i>(Поза графіком)</i>"


def get_next_outage_text(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = hhmm_to_mins(start_s, is_end=False)
    if s_min > now_mins:
      return (
          f"\nСледующее отключение по графику: <b>{start_s.strip()} –"
          f" {end_s.strip()}</b>"
      )
  return "\nСегодня плановых отключений больше нет"


def get_next_outage_text_uk(now: datetime) -> str:
  now_mins = now.hour * 60 + now.minute
  date_str = now.strftime("%Y-%m-%d")
  for slot in load_schedule(date_str):
    if "-" not in slot:
      continue
    start_s, end_s = slot.split("-", 1)
    s_min = hhmm_to_mins(start_s, is_end=False)
    if s_min > now_mins:
      return (
          f"\nНаступне відключення за графіком: <b>{start_s.strip()} –"
          f" {end_s.strip()}</b>"
      )
  return "\nСьогодні планових відключень більше немає"


def get_schedule_summary(now: datetime) -> dict:
  now_mins = now.hour * 60 + now.minute
  today_slots = load_schedule(now.strftime("%Y-%m-%d"))

  for slot in today_slots:
    if "-" not in slot:
      continue
    start_s, end_s = [part.strip() for part in slot.split("-", 1)]
    s_min = hhmm_to_mins(start_s, is_end=False)
    e_min = hhmm_to_mins(end_s, is_end=True)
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
    await _send_house_schedule(
        "Графік на сьогодні", today_date, today_status, today_slots
    )
  elif (
      today_date in state.sent_schedules
      and state.sent_schedules[today_date] != today_val
  ):
    await send_tg(
        _format_schedule_msg(
            "Обновился график на сегодня", today_date, today_status, today_slots
        )
    )
    await _send_house_schedule(
        "Оновився графік на сьогодні", today_date, today_status, today_slots
    )
  state.sent_schedules[today_date] = today_val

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
    is_new = tomorrow_date not in state.sent_schedules
    is_changed = (not is_new) and (
        state.sent_schedules[tomorrow_date] != tomorrow_val
    )

    if force_send or is_new or is_changed:
      title_ru = (
          "Обновился график на завтра" if is_changed else "График на завтра"
      )
      title_uk = (
          "Оновився графік на завтра" if is_changed else "Графік на завтра"
      )
      await send_tg(
          _format_schedule_msg(
              title_ru, tomorrow_date, tomorrow_status, tomorrow_slots
          )
      )
      await _send_house_schedule(
          title_uk, tomorrow_date, tomorrow_status, tomorrow_slots
      )
    state.sent_schedules[tomorrow_date] = tomorrow_val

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

    if start_str == target_time and warn_key not in state.sent_warnings:
      state.sent_warnings.add(warn_key)
      ru_text = (
          f"⚡ <b>Через 15 минут плановое отключение</b>\n"
          f"По графику (группа {DTEK_GROUP}): с {start_str} до {end_str}"
      )
      uk_text = (
          f"⚡ <b>Через 15 хвилин планове відключення</b>\n"
          f"За графіком (група {DTEK_GROUP}): з {start_str} до {end_str}"
      )
      await send_dual_tg(ru_text, uk_text)