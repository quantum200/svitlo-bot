from dataclasses import dataclass
from datetime import datetime, timedelta
import re
import state
from config import (
    DTEK_GITHUB_BRANCH,
    DTEK_GITHUB_REPO,
    DTEK_GROUP,
    DTEK_JSON_URL,
    DTEK_REGION,
    DTEK_REGION_LABEL_RU,
    DTEK_REGION_LABEL_UK,
    DTEK_REPO_RAW_BASE,
    GITHUB_TOKEN,
    HOUSE_CHAT_ID,
    TZ,
)
from services.http_client import get_http_client
from services.schedule_image import format_uk_date, generate_schedule_image
from services.telegram import send_dual_tg, send_tg, send_tg_photo
from storage import (
    get_outages_overlapping_range,
    get_schedule_record,
    load_schedule,
    mark_warning_sent,
    save_schedule,
)

_GROUP_SLUG = DTEK_GROUP.replace(".", "-")
_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
_last_commit_etag: str | None = None
_last_commit_sha: str | None = None


def _build_raw_base(commit_sha: str | None = None) -> str:
    if commit_sha and _SHA_RE.fullmatch(commit_sha):
        return f"https://raw.githubusercontent.com/{DTEK_GITHUB_REPO}/{commit_sha}"
    return DTEK_REPO_RAW_BASE


def _build_image_urls(
    status: str,
    is_tomorrow: bool = False,
    commit_sha: str | None = None,
) -> tuple[str, ...]:
    image_base = f"{_build_raw_base(commit_sha)}/images/{DTEK_REGION}"
    fallbacks = (
        f"{image_base}/gpv-{_GROUP_SLUG}-diff.png",
        f"{image_base}/gpv-{_GROUP_SLUG}.png",
    )
    if is_tomorrow:
        return (
            f"{image_base}/gpv-{_GROUP_SLUG}-bubbles-tomorrow.png",
            *fallbacks,
        )
    if status == "EmergencyShutdowns":
        return (
            f"{image_base}/gpv-{_GROUP_SLUG}-bubbles.png",
            f"{image_base}/gpv-{_GROUP_SLUG}-emergency-diff.png",
            f"{image_base}/gpv-{_GROUP_SLUG}-emergency.png",
            *fallbacks,
        )
    return (
        f"{image_base}/gpv-{_GROUP_SLUG}-bubbles.png",
        *fallbacks,
    )


async def _resolve_latest_commit_sha() -> tuple[str | None, bool]:
    global _last_commit_etag, _last_commit_sha
    url = f"https://api.github.com/repos/{DTEK_GITHUB_REPO}/commits"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "svitlo-bot",
    }
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    if _last_commit_etag:
        headers["If-None-Match"] = _last_commit_etag

    client = get_http_client()
    try:
        resp = await client.get(
            url,
            params={
                "path": f"data/{DTEK_REGION}.json",
                "sha": DTEK_GITHUB_BRANCH,
                "per_page": 1,
            },
            headers=headers,
            timeout=10.0,
        )
        if resp.status_code == 304:
            return _last_commit_sha, True
        if resp.status_code == 200:
            commits = resp.json()
            if isinstance(commits, list) and commits:
                sha = str(commits[0].get("sha", "")).strip()
                if _SHA_RE.fullmatch(sha):
                    _last_commit_sha = sha
                    etag = resp.headers.get("ETag")
                    if etag:
                        _last_commit_etag = etag
                    return sha, False
        else:
            print(f"[DTEK GITHUB COMMIT HTTP {resp.status_code}]")
    except Exception as exc:
        print("[DTEK GITHUB COMMIT CHECK ERROR]", exc)
    return None, False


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


def _parse_slot(slot: str) -> tuple[str, str, int, int] | None:
    if "-" not in slot:
        return None
    try:
        start_s, end_s = [part.strip() for part in slot.split("-", 1)]
        s_min = hhmm_to_mins(start_s, is_end=False)
        e_min = hhmm_to_mins(end_s, is_end=True)
        return start_s, end_s, s_min, e_min
    except ValueError:
        return None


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
    for s_min, e_min in intervals[1:]:
        if s_min == merged[-1][1]:
            merged[-1][1] = e_min
        else:
            merged.append([s_min, e_min])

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
    schedules_off = "не діє" in text or "не діють" in text
    return has_emergency and schedules_off


def _is_emergency_date(date_str: str) -> bool:
    record = get_schedule_record(date_str)
    return bool(record and record.status == "EmergencyShutdowns")


def _format_schedule_msg(
    title: str,
    date_str: str,
    status: str,
    slots: list[str],
    lang: str = "ru",
) -> str:
    if lang == "uk":
        display_date = format_uk_date(date_str)
        header = (
            f"📅 <b>{title}</b> ({display_date})\n"
            f"Група <b>{DTEK_GROUP}</b> ({DTEK_REGION_LABEL_UK})\n"
        )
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

    header = (
        f"📅 <b>{title}</b> ({date_str})\n"
        f"Группа <b>{DTEK_GROUP}</b> ({DTEK_REGION_LABEL_RU})\n"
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


async def _fetch_dtek_image(
    status: str,
    is_tomorrow: bool = False,
    commit_sha: str | None = None,
) -> bytes | None:
    urls = _build_image_urls(status, is_tomorrow=is_tomorrow, commit_sha=commit_sha)
    client = get_http_client()
    try:
        for url in urls:
            resp = await client.get(
                url,
                headers={"Cache-Control": "no-cache"},
                timeout=15.0,
            )
            if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                return resp.content
    except Exception as exc:
        print("[DTEK IMAGE ERROR]", exc)
    return None


async def _send_schedule_both(
    title_ru: str,
    title_uk: str,
    date_str: str,
    status: str,
    slots: list[str],
    is_tomorrow: bool = False,
    commit_sha: str | None = None,
) -> None:
    ru_text = _format_schedule_msg(title_ru, date_str, status, slots, lang="ru")
    uk_text = (
        _format_schedule_msg(title_uk, date_str, status, slots, lang="uk")
        if HOUSE_CHAT_ID
        else ""
    )

    if status == "EmergencyShutdowns" and not slots:
        await send_tg(ru_text)
        if HOUSE_CHAT_ID:
            await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)
        return

    img_bytes = await _fetch_dtek_image(
        status,
        is_tomorrow=is_tomorrow,
        commit_sha=commit_sha,
    )
    if img_bytes:
        await send_tg_photo(img_bytes, ru_text)
        if HOUSE_CHAT_ID:
            await send_tg_photo(img_bytes, uk_text, chat_id=HOUSE_CHAT_ID)
        return

    try:
        ru_img = generate_schedule_image(date_str, slots, title_ru, lang="ru")
        await send_tg_photo(ru_img, ru_text)
    except Exception as exc:
        print("[SCHEDULE IMG FALLBACK RU ERROR]", exc)
        await send_tg(ru_text)

    if HOUSE_CHAT_ID:
        try:
            uk_img = generate_schedule_image(date_str, slots, title_uk, lang="uk")
            await send_tg_photo(uk_img, uk_text, chat_id=HOUSE_CHAT_ID)
        except Exception as exc:
            print("[SCHEDULE IMG FALLBACK UK ERROR]", exc)
            await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)


def _find_expected_power_on(now: datetime) -> tuple[str | None, bool]:
    now_mins = now.hour * 60 + now.minute
    today_str = now.strftime("%Y-%m-%d")
    tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(today_str)

    tomorrow_slots = load_schedule(tomorrow_str)
    tomorrow_midnight_end: str | None = None
    for raw_slot in tomorrow_slots:
        parsed = _parse_slot(raw_slot)
        if parsed and parsed[2] == 0:
            tomorrow_midnight_end = parsed[1]
            break

    for raw_slot in load_schedule(today_str):
        parsed = _parse_slot(raw_slot)
        if not parsed:
            continue
        _, end_s, s_min, e_min = parsed
        if (s_min - 20) <= now_mins < e_min:
            if e_min == 24 * 60 and tomorrow_midnight_end:
                return tomorrow_midnight_end, is_emergency
            return end_s, is_emergency

    if now_mins >= (24 * 60 - 20) and tomorrow_midnight_end:
        return tomorrow_midnight_end, is_emergency

    return None, is_emergency


def get_expected_power_on_text(now: datetime) -> str:
    end_time, is_emergency = _find_expected_power_on(now)
    if end_time:
        if is_emergency:
            return (
                f"\nОриентировочно по графику должны дать в <b>{end_time}</b>\n"
                "<i>(Экстренные отключения — график может не соблюдаться)</i>"
            )
        return f"\nПо графику должны дать в <b>{end_time}</b>"
    if is_emergency:
        return "\n<i>(Экстренные отключения)</i>"
    return "\n<i>(Вне графика)</i>"


def get_expected_power_on_text_uk(now: datetime) -> str:
    end_time, is_emergency = _find_expected_power_on(now)
    if end_time:
        if is_emergency:
            return (
                f"\nОрієнтовно за графіком мають увімкнути о <b>{end_time}</b>\n"
                "<i>(Екстрені відключення — графік може не дотримуватися)</i>"
            )
        return f"\nЗа графіком мають увімкнути о <b>{end_time}</b>"
    if is_emergency:
        return "\n<i>(Екстрені відключення)</i>"
    return "\n<i>(Поза графіком)</i>"


def _find_next_outage(now: datetime) -> tuple[str | None, str | None, bool, bool]:
    now_mins = now.hour * 60 + now.minute
    today_str = now.strftime("%Y-%m-%d")
    is_emergency = _is_emergency_date(today_str)

    for raw_slot in load_schedule(today_str):
        parsed = _parse_slot(raw_slot)
        if not parsed:
            continue
        start_s, end_s, s_min, _ = parsed
        if s_min > now_mins:
            return start_s, end_s, False, is_emergency

    tomorrow_str = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    for raw_slot in load_schedule(tomorrow_str):
        parsed = _parse_slot(raw_slot)
        if parsed:
            start_s, end_s, _, _ = parsed
            return start_s, end_s, True, _is_emergency_date(tomorrow_str)

    return None, None, False, is_emergency


def get_next_outage_text(now: datetime) -> str:
    start_s, end_s, is_tomorrow, is_emergency = _find_next_outage(now)
    if start_s and end_s:
        day_prefix = "завтра " if is_tomorrow else ""
        if is_emergency:
            return (
                f"\nОриентировочно следующее отключение: {day_prefix}"
                f"<b>{start_s} – {end_s}</b>\n"
                "<i>(Экстренные отключения — график может не соблюдаться)</i>"
            )
        return (
            f"\nСледующее отключение по графику: {day_prefix}"
            f"<b>{start_s} – {end_s}</b>"
        )
    if is_emergency:
        return "\nСейчас действуют экстренные отключения"
    return "\nСегодня плановых отключений больше нет"


def get_next_outage_text_uk(now: datetime) -> str:
    start_s, end_s, is_tomorrow, is_emergency = _find_next_outage(now)
    if start_s and end_s:
        day_prefix = "завтра " if is_tomorrow else ""
        if is_emergency:
            return (
                f"\nОрієнтовно наступне відключення: {day_prefix}"
                f"<b>{start_s} – {end_s}</b>\n"
                "<i>(Екстрені відключення — графік може не дотримуватися)</i>"
            )
        return (
            f"\nНаступне відключення за графіком: {day_prefix}"
            f"<b>{start_s} – {end_s}</b>"
        )
    if is_emergency:
        return "\nЗараз діють екстрені відключення"
    return "\nСьогодні планових відключень більше немає"


def get_schedule_summary(now: datetime) -> dict:
    now_mins = now.hour * 60 + now.minute
    today_slots = load_schedule(now.strftime("%Y-%m-%d"))

    for raw_slot in today_slots:
        parsed = _parse_slot(raw_slot)
        if not parsed:
            continue
        start_s, end_s, s_min, e_min = parsed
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
    for raw_slot in load_schedule(tomorrow_str):
        parsed = _parse_slot(raw_slot)
        if parsed:
            start_s, end_s, _, _ = parsed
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


def _parse_unix_date(ts_val) -> str:
    if ts_val is None:
        return ""
    try:
        return datetime.fromtimestamp(int(ts_val), TZ).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


def _cached_day_payload(date_str: str) -> dict:
    rec = get_schedule_record(date_str)
    return {
        "date": date_str,
        "status": rec.status if rec else "",
        "slots": list(rec.slots) if rec else [],
    }


def _extract_fact_by_date(data: dict) -> dict[str, dict]:
    fact_data = (data.get("fact") or {}).get("data") or {}
    by_date: dict[str, dict] = {}
    for ts_str, groups in fact_data.items():
        dt_str = _parse_unix_date(ts_str)
        if dt_str and isinstance(groups, dict):
            by_date[dt_str] = groups
    return by_date


async def _sync_day_schedule(
    date_str: str,
    status: str,
    slots: list[str],
    *,
    is_tomorrow: bool,
    force_send: bool,
    silent_if_empty: bool,
    was_completely_empty: bool,
    commit_sha: str | None,
) -> None:
    payload_hash = f"{status}|{','.join(slots)}"
    prev = get_schedule_record(date_str)
    is_new = prev is None
    is_changed = prev is not None and prev.payload_hash != payload_hash

    if is_new or is_changed:
        await save_schedule(date_str, status, slots, payload_hash)

    suppress_initial = (
        silent_if_empty and was_completely_empty and is_new and not force_send
    )
    if suppress_initial or not (force_send or is_new or is_changed):
        return

    day_ru = "завтра" if is_tomorrow else "сегодня"
    day_uk = "завтра" if is_tomorrow else "сьогодні"
    if is_changed and not force_send:
        title_ru = f"Обновился график на {day_ru}"
        title_uk = f"Оновився графік на {day_uk}"
    else:
        title_ru = f"График на {day_ru}"
        title_uk = f"Графік на {day_uk}"

    await _send_schedule_both(
        title_ru,
        title_uk,
        date_str,
        status,
        slots,
        is_tomorrow=is_tomorrow,
        commit_sha=commit_sha,
    )


async def fetch_yasno_schedule(
    force_send: bool = False,
    silent_if_empty: bool = False,
) -> dict:
    now = datetime.now(TZ)
    today_date = now.strftime("%Y-%m-%d")
    tomorrow_date = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    commit_sha, unchanged = await _resolve_latest_commit_sha()
    if unchanged and not force_send and today_date in state.schedules:
        return {
            "ok": True,
            "unchanged": True,
            "commit": commit_sha,
            "group": DTEK_GROUP,
            "today": _cached_day_payload(today_date),
            "tomorrow": _cached_day_payload(tomorrow_date),
        }

    json_url = (
        f"{_build_raw_base(commit_sha)}/data/{DTEK_REGION}.json"
        if commit_sha
        else DTEK_JSON_URL
    )
    client = get_http_client()
    try:
        resp = await client.get(
            json_url,
            headers={"Cache-Control": "no-cache"},
            timeout=15.0,
        )
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        data = resp.json()
    except Exception as exc:
        print("[DTEK JSON ERROR]", exc)
        return {"ok": False, "error": str(exc)}

    by_date = _extract_fact_by_date(data)
    fact_today_date = _parse_unix_date((data.get("fact") or {}).get("today"))
    group_key = f"GPV{DTEK_GROUP}"

    was_completely_empty = len(state.schedules) == 0
    is_emergency = _is_emergency_attention(data)

    today_groups = by_date.get(today_date) or {}
    today_hours = today_groups.get(group_key) or today_groups.get(DTEK_GROUP)
    today_status = ""
    today_slots: list[str] = _extract_dtek_slots(today_hours) if today_hours else []

    if is_emergency and (today_hours or fact_today_date == today_date):
        today_status = "EmergencyShutdowns"
    elif today_hours:
        today_status = "ScheduleApplies"

    if today_status:
        await _sync_day_schedule(
            today_date,
            today_status,
            today_slots,
            is_tomorrow=False,
            force_send=force_send,
            silent_if_empty=silent_if_empty,
            was_completely_empty=was_completely_empty,
            commit_sha=commit_sha,
        )

    tomorrow_groups = by_date.get(tomorrow_date) or {}
    tomorrow_hours = tomorrow_groups.get(group_key) or tomorrow_groups.get(DTEK_GROUP)
    tomorrow_status = ""
    tomorrow_slots: list[str] = []

    if tomorrow_hours:
        tomorrow_status = "ScheduleApplies"
        tomorrow_slots = _extract_dtek_slots(tomorrow_hours)
        await _sync_day_schedule(
            tomorrow_date,
            tomorrow_status,
            tomorrow_slots,
            is_tomorrow=True,
            force_send=force_send,
            silent_if_empty=silent_if_empty,
            was_completely_empty=was_completely_empty,
            commit_sha=commit_sha,
        )

    return {
        "ok": True,
        "commit": commit_sha,
        "group": DTEK_GROUP,
        "today": {"date": today_date, "status": today_status, "slots": today_slots},
        "tomorrow": {
            "date": tomorrow_date,
            "status": tomorrow_status,
            "slots": tomorrow_slots,
        },
    }


@dataclass(frozen=True)
class _ScheduledSlot:
    date_str: str
    start_s: str
    end_s: str
    start_dt: datetime
    end_dt: datetime


def _get_day_slots(date_str: str) -> list[_ScheduledSlot]:
    if _is_emergency_date(date_str):
        return []
    y, mo, d = map(int, date_str.split("-"))
    next_day = datetime(y, mo, d, tzinfo=TZ) + timedelta(days=1)
    result: list[_ScheduledSlot] = []

    for raw_slot in load_schedule(date_str):
        parsed = _parse_slot(raw_slot)
        if not parsed:
            continue
        start_s, end_s, s_min, e_min = parsed
        if not (0 <= s_min < 24 * 60) or e_min <= s_min:
            continue
        s_hh, s_mm = divmod(s_min, 60)
        start_dt = datetime(y, mo, d, s_hh, s_mm, tzinfo=TZ)
        if e_min >= 24 * 60:
            end_dt = datetime(next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=TZ)
        else:
            e_hh, e_mm = divmod(e_min, 60)
            end_dt = datetime(y, mo, d, e_hh, e_mm, tzinfo=TZ)
        result.append(
            _ScheduledSlot(
                date_str=date_str,
                start_s=start_s,
                end_s=end_s,
                start_dt=start_dt,
                end_dt=end_dt,
            )
        )

    result.sort(key=lambda item: item.start_dt)
    return result


async def _maybe_send_skipped_notice(slot: _ScheduledSlot) -> None:
    skip_key = f"{slot.date_str}_{slot.start_s}_skipped"
    if skip_key in state.sent_warnings:
        return

    rows = await get_outages_overlapping_range(
        slot.start_dt - timedelta(minutes=20),
        slot.end_dt,
    )
    if rows:
        state.sent_warnings.add(skip_key)
        return

    await mark_warning_sent(skip_key)
    ru_text = (
        f"✅ <b>Плановое отключение с {slot.start_s} до {slot.end_s} не состоялось</b>"
        " — свет не выключали"
    )
    uk_text = (
        f"✅ <b>Планове відключення з {slot.start_s} до {slot.end_s} не відбулося</b>"
        " — світло не вимикали"
    )
    await send_dual_tg(ru_text, uk_text)


async def _check_skipped_slots(now: datetime) -> None:
    if not state.esp_seen:
        return

    candidate_dates = [
        (now - timedelta(days=1)).strftime("%Y-%m-%d"),
        now.strftime("%Y-%m-%d"),
    ]
    for date_str in candidate_dates:
        day_slots = _get_day_slots(date_str)
        for idx, slot in enumerate(day_slots):
            if slot.end_dt > now:
                continue
            if idx + 1 < len(day_slots):
                next_slot = day_slots[idx + 1]
                mins_until_next = (next_slot.start_dt - now).total_seconds() / 60.0
                if 28.0 <= mins_until_next <= 31.0:
                    await _maybe_send_skipped_notice(slot)
            else:
                mins_since_end = (now - slot.end_dt).total_seconds() / 60.0
                if 5.0 <= mins_since_end <= 10.0:
                    await _maybe_send_skipped_notice(slot)


async def _check_upcoming_warnings(now: datetime) -> None:
    candidate_dates = [
        now.strftime("%Y-%m-%d"),
        (now + timedelta(days=1)).strftime("%Y-%m-%d"),
    ]
    for date_str in candidate_dates:
        for slot in _get_day_slots(date_str):
            mins_until = (slot.start_dt - now).total_seconds() / 60.0
            if 13.0 <= mins_until <= 16.0:
                warn_key = f"{slot.date_str}_{slot.start_s}"
                if warn_key in state.sent_warnings:
                    continue
                await mark_warning_sent(warn_key)
                ru_text = (
                    f"⚡ <b>Через 15 минут плановое отключение</b>\n"
                    f"По графику (группа {DTEK_GROUP}): с {slot.start_s} до {slot.end_s}"
                )
                uk_text = (
                    f"⚡ <b>Через 15 хвилин планове відключення</b>\n"
                    f"За графіком (група {DTEK_GROUP}): з {slot.start_s} до {slot.end_s}"
                )
                await send_dual_tg(ru_text, uk_text)


async def check_schedule_warning() -> None:
    if state.active_outage is not None:
        return

    now = datetime.now(TZ)
    await _check_skipped_slots(now)
    await _check_upcoming_warnings(now)
