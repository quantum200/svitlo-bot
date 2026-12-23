import sqlite3
from datetime import datetime, timedelta
import httpx
import state
from config import DB_PATH, DTEK_GROUP, HOUSE_CHAT_ID, TZ
from services.schedule_image import format_uk_date
from services.telegram import send_dual_tg, send_tg, send_tg_photo
from storage import load_schedule, save_schedule

DTEK_JSON_URL = (
    "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/data/kyiv.json"
)
_GROUP_SLUG = DTEK_GROUP.replace(".", "-")
DTEK_IMAGE_URLS = (
    "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/"
    f"images/kyiv/gpv-{_GROUP_SLUG}-emergency-diff.png",
    "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/"
    f"images/kyiv/gpv-{_GROUP_SLUG}-emergency.png",
    "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/"
    f"images/kyiv/gpv-{_GROUP_SLUG}-diff.png",
    "https://raw.githubusercontent.com/uapowerguardkit/outage-data-ua/main/"
    f"images/kyiv/gpv-{_GROUP_SLUG}.png",
)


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


def _extract_dtek_slots(hours_map: dict) -> list[str]:
    intervals: list[tuple[int, int]] = []
    for hour_idx in range(1, 25):
        val = str(hours_map.get(str(hour_idx), "")).lower().strip()
        start_min = (hour_idx - 1) * 60
        if val == "no":
            intervals.append((start_min, start_min + 60))
        elif val == "first":
            intervals.append((start_min, start_min + 30))
        elif val == "second":
            intervals.append((start_min + 30, start_min + 60))

    if not intervals:
        return []

    merged: list[list[int]] = [[intervals[0][0], intervals[0][1]]]
    for s, e in intervals[1:]:
        if s == merged[-1][1]:
            merged[-1][1] = e
        else:
            merged.append([s, e])

    return [f"{mins_to_hhmm(s)}-{mins_to_hhmm(e)}" for s, e in merged]


def _is_emergency_attention(data: dict) -> bool:
    attention = data.get("attention")
    text = (
        str(attention.get("text") or "")
        if isinstance(attention, dict)
        else str(attention or "")
    ).lower()
    if not text:
        return False
    has_emergency = "екстрен" in text or "аварійн" in text
    schedules_off = "не діють" in text
    return has_emergency and schedules_off


def _is_emergency_date(date_str: str) -> bool:
    return state.sent_schedules.get(date_str, "").startswith("EmergencyShutdowns")


def _format_schedule_msg(
    title: str, date_str: str, status: str, slots: list[str]
) -> str:
    header = (
        f"📅 <b>{title}</b> ({date_str})\nГруппа <b>{DTEK_GROUP}</b> (ДТЕК Киев)\n"
    )
    if status == "EmergencyShutdowns":
        if not slots:
            return (
                header
                + "\n⚠️ <b>Экстренные отключения!</b> Графики временно не действуют."
            )
        lines = [f"• {s.replace('-', ' – ')}" for s in slots]
        return (
            header
            + "\n⚠️ <b>Действуют экстренные отключения</b> — график может не соблюдаться.\n"
            + "\n<b>Ориентировочные отключения:</b>\n"
            + "\n".join(lines)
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
        if not slots:
            return (
                header
                + "\n⚠️ <b>Екстрені відключення!</b> Графіки тимчасово не діють."
            )
        lines = [f"• {s.replace('-', ' – ')}" for s in slots]
        return (
            header
            + "\n⚠️ <b>Діють екстрені відключення</b> — графік може не дотримуватися.\n"
            + "\n<b>Орієнтовні відключення:</b>\n"
            + "\n".join(lines)
        )
    if not slots:
        return header + "\n✅ Планових відключень не очікується."
    lines = [f"• {s.replace('-', ' – ')}" for s in slots]
    return header + "\n<b>Відключення:</b>\n" + "\n".join(lines)


async def _fetch_dtek_image() -> bytes | None:
    ts = int(datetime.now(TZ).timestamp())
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            for url in DTEK_IMAGE_URLS:
                resp = await client.get(
                    url,
                    params={"t": ts},
                    headers={"Cache-Control": "no-cache"},
                )
                if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                    return resp.content
                print(f"[DTEK IMAGE WARN] {url} -> HTTP {resp.status_code}")
    except Exception as e:
        print("[DTEK IMAGE ERROR]", e)
    return None


async def _send_schedule_both(
    title_ru: str, title_uk: str, date_str: str, status: str, slots: list[str]
):
    ru_text = _format_schedule_msg(title_ru, date_str, status, slots)
    uk_text = (
        _format_schedule_caption_uk(title_uk, date_str, status, slots)
        if HOUSE_CHAT_ID
        else ""
    )

    if status == "EmergencyShutdowns" and not slots:
        await send_tg(ru_text)
        if HOUSE_CHAT_ID:
            await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)
        return

    img_bytes = await _fetch_dtek_image()
    if img_bytes:
        await send_tg_photo(img_bytes, ru_text)
        if HOUSE_CHAT_ID:
            await send_tg_photo(img_bytes, uk_text, chat_id=HOUSE_CHAT_ID)
    else:
        await send_tg(ru_text)
        if HOUSE_CHAT_ID:
            await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)


def get_expected_power_on_text(now: datetime) -> str:
    now_mins = now.hour * 60 + now.minute
    date_str = now.strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(date_str)
    for slot in load_schedule(date_str):
        if "-" not in slot:
            continue
        start_s, end_s = slot.split("-", 1)
        s_min = hhmm_to_mins(start_s, is_end=False)
        e_min = hhmm_to_mins(end_s, is_end=True)
        if (s_min - 20) <= now_mins < e_min:
            if is_emergency:
                return (
                    f"\nОриентировочно по графику должны дать в <b>{end_s.strip()}</b>\n"
                    "<i>(Экстренные отключения — график может не соблюдаться)</i>"
                )
            return f"\nПо графику должны дать в <b>{end_s.strip()}</b>"
    if is_emergency:
        return "\n<i>(Экстренные отключения)</i>"
    return "\n<i>(Вне графика)</i>"


def get_expected_power_on_text_uk(now: datetime) -> str:
    now_mins = now.hour * 60 + now.minute
    date_str = now.strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(date_str)
    for slot in load_schedule(date_str):
        if "-" not in slot:
            continue
        start_s, end_s = slot.split("-", 1)
        s_min = hhmm_to_mins(start_s, is_end=False)
        e_min = hhmm_to_mins(end_s, is_end=True)
        if (s_min - 20) <= now_mins < e_min:
            if is_emergency:
                return (
                    f"\nОрієнтовно за графіком мають увімкнути о <b>{end_s.strip()}</b>\n"
                    "<i>(Екстрені відключення — графік може не дотримуватися)</i>"
                )
            return f"\nЗа графіком мають увімкнути о <b>{end_s.strip()}</b>"
    if is_emergency:
        return "\n<i>(Екстрені відключення)</i>"
    return "\n<i>(Поза графіком)</i>"


def get_next_outage_text(now: datetime) -> str:
    now_mins = now.hour * 60 + now.minute
    date_str = now.strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(date_str)
    for slot in load_schedule(date_str):
        if "-" not in slot:
            continue
        start_s, end_s = slot.split("-", 1)
        s_min = hhmm_to_mins(start_s, is_end=False)
        if s_min > now_mins:
            if is_emergency:
                return (
                    f"\nОриентировочно следующее отключение: <b>{start_s.strip()} –"
                    f" {end_s.strip()}</b>\n"
                    "<i>(Экстренные отключения — график может не соблюдаться)</i>"
                )
            return (
                f"\nСледующее отключение по графику: <b>{start_s.strip()} –"
                f" {end_s.strip()}</b>"
            )
    if is_emergency:
        return "\nСейчас действуют экстренные отключения"
    return "\nСегодня плановых отключений больше нет"


def get_next_outage_text_uk(now: datetime) -> str:
    now_mins = now.hour * 60 + now.minute
    date_str = now.strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(date_str)
    for slot in load_schedule(date_str):
        if "-" not in slot:
            continue
        start_s, end_s = slot.split("-", 1)
        s_min = hhmm_to_mins(start_s, is_end=False)
        if s_min > now_mins:
            if is_emergency:
                return (
                    f"\nОрієнтовно наступне відключення: <b>{start_s.strip()} –"
                    f" {end_s.strip()}</b>\n"
                    "<i>(Екстрені відключення — графік може не дотримуватися)</i>"
                )
            return (
                f"\nНаступне відключення за графіком: <b>{start_s.strip()} –"
                f" {end_s.strip()}</b>"
            )
    if is_emergency:
        return "\nЗараз діють екстрені відключення"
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
            resp = await client.get(
                DTEK_JSON_URL, headers={"Cache-Control": "no-cache"}
            )
            if resp.status_code != 200:
                return {"ok": False, "error": f"HTTP {resp.status_code}"}
            data = resp.json()
    except Exception as e:
        print("[DTEK JSON ERROR]", e)
        return {"ok": False, "error": str(e)}

    fact_data = (data.get("fact") or {}).get("data") or {}
    by_date: dict[str, dict] = {}
    for ts_str, groups in fact_data.items():
        try:
            dt_str = datetime.fromtimestamp(int(ts_str), TZ).strftime("%Y-%m-%d")
            if isinstance(groups, dict):
                by_date[dt_str] = groups
        except (ValueError, TypeError):
            continue

    now = datetime.now(TZ)
    today_date = now.strftime("%Y-%m-%d")
    tomorrow_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    group_key = f"GPV{DTEK_GROUP}"

    is_emergency = _is_emergency_attention(data)
    today_groups = by_date.get(today_date) or {}
    today_hours = today_groups.get(group_key) or today_groups.get(DTEK_GROUP)

    today_status = ""
    today_slots: list[str] = _extract_dtek_slots(today_hours) if today_hours else []

    if is_emergency:
        today_status = "EmergencyShutdowns"
        save_schedule(today_slots, today_date)
    elif today_hours:
        today_status = "ScheduleApplies"
        save_schedule(today_slots, today_date)

    if today_status:
        today_val = f"{today_status}|{','.join(today_slots)}"
        if force_send:
            await _send_schedule_both(
                "График на сегодня",
                "Графік на сьогодні",
                today_date,
                today_status,
                today_slots,
            )
        elif (
            today_date in state.sent_schedules
            and state.sent_schedules[today_date] != today_val
        ):
            await _send_schedule_both(
                "Обновился график на сегодня",
                "Оновився графік на сьогодні",
                today_date,
                today_status,
                today_slots,
            )
        state.sent_schedules[today_date] = today_val

    tomorrow_groups = by_date.get(tomorrow_date) or {}
    tomorrow_hours = tomorrow_groups.get(group_key) or tomorrow_groups.get(
        DTEK_GROUP
    )
    tomorrow_status = ""
    tomorrow_slots: list[str] = []

    if tomorrow_hours:
        tomorrow_status = "ScheduleApplies"
        tomorrow_slots = _extract_dtek_slots(tomorrow_hours)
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
            await _send_schedule_both(
                title_ru,
                title_uk,
                tomorrow_date,
                tomorrow_status,
                tomorrow_slots,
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
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
        )
        is_power_off = cur.fetchone() is not None
    finally:
        conn.close()
    if is_power_off:
        return

    now = datetime.now(TZ)
    target_dt = now + timedelta(minutes=15)
    target_time = target_dt.strftime("%H:%M")
    target_date = target_dt.strftime("%Y-%m-%d")

    if _is_emergency_date(target_date):
        return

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