import asyncio
import html
import re
from datetime import datetime, timedelta
import state
from config import (
    ALERTS_REGION_UID,
    ALERTS_TOKEN,
    ALERTS_URL,
    ALERT_REGION_NAME,
    ALERT_THREAT_CHANNELS,
    ALERT_TYPES_MAP,
    TZ,
)
from services.http_client import get_http_client
from services.telegram import edit_tg, send_tg
from storage import delete_bot_state, set_bot_state

_CLEAR_KEYWORDS = (
    "відбій",
    "отбой",
    "локаційно чисто",
    "чисто по",
    "загрози немає",
    "небезпеки немає",
    "дорозвідк",
    "🟢",
)

_NEWS_NOISE_KEYWORDS = (
    "наслідк",
    "пошкоджен",
    "постраждал",
    "рятувальник",
    "дснс повідомляє",
    "дтп",
)

_ALERT_CUE_KEYWORDS = (
    "увага",
    "тривог",
    "небезпек",
    "загроз",
    "оголошен",
    "зліт",
    "пуск",
    "балістик",
    "балістич",
    "баллистик",
    "міг-31",
    "миг-31",
    "кинджал",
    "кінжал",
    "дронов",
    "бпла",
    "шахед",
    "ракетн",
    "червон",
    "жовт",
    "🔴",
    "🟡",
    "🚨",
)

_BALLISTIC_KEYWORDS = ("балістик", "балістич", "баллистик")
_MIG_KEYWORDS = ("міг-31", "миг-31", "кинджал", "кінжал")
_MISSILE_RED_KEYWORDS = (
    "ракетн",
    "ракета",
    "ракети",
    "крилат",
    "калібр",
    "червон",
    "🔴",
)
_DRONE_YELLOW_KEYWORDS = (
    "дронов",
    "дрон",
    "бпла",
    "шахед",
    "shahed",
    "геран",
    "жовт",
    "🟡",
)

_FOOTER_MARKERS = ("підписатися", "запропонувати новину")
_MAX_POST_AGE = timedelta(minutes=15)
_MAX_ALERT_POST_LEN = 450
_ENRICH_DELAYS_SECONDS = (20, 25)
_background_tasks: set[asyncio.Task] = set()


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    except ValueError:
        return None


def _clean_post_text(raw_html: str) -> str:
    stripped = re.sub(r"<[^>]+>", " ", raw_html)
    text = html.unescape(stripped)
    text = re.sub(r"\s+", " ", text).strip().lower()
    for marker in _FOOTER_MARKERS:
        idx = text.find(marker)
        if idx != -1:
            text = text[:idx].strip()
    return text


def _classify_post_text(text: str) -> str | None:
    if not text or len(text) > _MAX_ALERT_POST_LEN:
        return None
    if any(word in text for word in _CLEAR_KEYWORDS):
        return None
    if not any(cue in text for cue in _ALERT_CUE_KEYWORDS):
        return None
    if "увага" not in text and "оголошен" not in text:
        if any(noise in text for noise in _NEWS_NOISE_KEYWORDS):
            return None

    if any(word in text for word in _BALLISTIC_KEYWORDS):
        return "🔴 Красный уровень — баллистика"
    if any(word in text for word in _MIG_KEYWORDS):
        return "🔴 Красный уровень — МиГ-31К"
    if any(word in text for word in _MISSILE_RED_KEYWORDS):
        return "🔴 Красный уровень — ракетная угроза"
    if any(word in text for word in _DRONE_YELLOW_KEYWORDS):
        return "🟡 Жёлтый уровень — БпЛА"
    return None


async def fetch_channel_threat(channel: str) -> str | None:
    client = get_http_client()
    try:
        resp = await client.get(f"https://t.me/s/{channel}", timeout=10.0)
        if resp.status_code != 200:
            return None
        page_html = resp.text
    except Exception as exc:
        print(f"[THREAT CHANNEL ERROR @{channel}]", exc)
        return None

    blocks = page_html.split("tgme_widget_message_wrap")[-8:]
    now = datetime.now(TZ)

    for block in reversed(blocks):
        time_match = re.search(r'<time[^>]+datetime="([^"]+)"', block)
        if time_match:
            post_dt = _parse_iso_datetime(time_match.group(1))
            if post_dt is not None and (now - post_dt) > _MAX_POST_AGE:
                continue

        text_match = re.search(
            r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>',
            block,
            re.DOTALL,
        )
        if not text_match:
            continue

        threat = _classify_post_text(_clean_post_text(text_match.group(1)))
        if threat:
            return threat
    return None


async def fetch_threat_level() -> tuple[str | None, str | None]:
    for channel in ALERT_THREAT_CHANNELS:
        threat = await fetch_channel_threat(channel)
        if threat:
            return threat, channel
    return None, None


async def _enrich_alert_message_later(
    message_id: int,
    now_str: str,
    expected_start: datetime | None,
) -> None:
    for delay in _ENRICH_DELAYS_SECONDS:
        await asyncio.sleep(delay)
        if state.last_alert_status != "AIR" or state.alert_start_time != expected_start:
            return
        threat, _ = await fetch_threat_level()
        if threat:
            await edit_tg(
                message_id,
                f"🚨 <b>Воздушная тревога!</b> ({now_str})\n{threat}",
            )
            return


def _schedule_enrichment(
    message_id: int,
    now_str: str,
    expected_start: datetime | None,
) -> None:
    task = asyncio.create_task(
        _enrich_alert_message_later(message_id, now_str, expected_start)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def fetch_kyiv_alert_state() -> tuple[bool, str | None, datetime | None]:
    client = get_http_client()

    if ALERTS_TOKEN:
        url = "https://api.alerts.in.ua/v1/alerts/active.json"
        headers = {"Authorization": f"Bearer {ALERTS_TOKEN}"}
        try:
            resp = await client.get(url, headers=headers, timeout=10.0)
            if resp.status_code == 200:
                data = resp.json()
                alerts = data.get("alerts", [])
                region_alerts = [
                    item
                    for item in alerts
                    if str(item.get("location_uid")) == str(ALERTS_REGION_UID)
                ]
                if not region_alerts:
                    return True, None, None
                details = [
                    ALERT_TYPES_MAP.get(
                        item.get("alert_type"),
                        item.get("alert_type", "Тревога"),
                    )
                    for item in region_alerts
                ]
                started_candidates = [
                    _parse_iso_datetime(item.get("started_at"))
                    for item in region_alerts
                ]
                valid_starts = [dt for dt in started_candidates if dt is not None]
                started_at = min(valid_starts) if valid_starts else None
                return True, ", ".join(details), started_at
            print(f"[ALERTS.IN.UA HTTP {resp.status_code}]", resp.text[:200])
        except Exception as exc:
            print("[ALERTS.IN.UA ERROR]", exc)

    try:
        resp = await client.get(ALERTS_URL, timeout=10.0)
        if resp.status_code != 200:
            return False, None, None
        data = resp.json()
    except Exception as exc:
        print("[UBILLING ERROR]", exc)
        return False, None, None

    states = data.get("states") or {}
    region = (
        states.get(f"м. {ALERT_REGION_NAME}")
        or states.get(ALERT_REGION_NAME)
        or states.get("м. Київ")
        or states.get("Київ")
    )
    if not isinstance(region, dict):
        return False, None, None
    if bool(region.get("alertnow", False)):
        started_at = _parse_iso_datetime(region.get("changed"))
        return True, "Воздушная тревога", started_at
    return True, None, None


def _format_duration(total_mins: int) -> str:
    h, m = divmod(max(total_mins, 0), 60)
    if h > 0:
        return f"{h} ч {m:02d} мин"
    return f"{m} мин"


async def _persist_alert_state(status: str, started_at: datetime | None) -> None:
    try:
        await set_bot_state("last_alert_status", status)
        if started_at is not None:
            await set_bot_state("alert_start_time", started_at.isoformat())
        else:
            await delete_bot_state("alert_start_time")
    except Exception as exc:
        print("[ALERT STATE SAVE ERROR]", exc)


async def check_air_raid_alert() -> None:
    ok, current_alert_info, api_started_at = await fetch_kyiv_alert_state()
    if not ok:
        return

    current_status = "AIR" if current_alert_info else "NONE"
    now = datetime.now(TZ)

    if state.last_alert_status is None:
        state.last_alert_status = current_status
        state.alert_start_time = (
            (api_started_at or now) if current_status == "AIR" else None
        )
        await _persist_alert_state(current_status, state.alert_start_time)
        return

    if current_status != state.last_alert_status:
        now_str = now.strftime("%H:%M")
        if current_status == "AIR":
            state.alert_start_time = api_started_at or now
            state.last_alert_status = current_status
            await _persist_alert_state(current_status, state.alert_start_time)

            threat, _ = await fetch_threat_level()
            if threat:
                await send_tg(f"🚨 <b>Воздушная тревога!</b> ({now_str})\n{threat}")
            else:
                msg_id = await send_tg(f"🚨 <b>{current_alert_info}!</b> ({now_str})")
                if msg_id:
                    _schedule_enrichment(msg_id, now_str, state.alert_start_time)
        else:
            prev_start = state.alert_start_time
            state.alert_start_time = None
            state.last_alert_status = current_status
            await _persist_alert_state(current_status, None)

            if prev_start is not None:
                total_mins = max(0, int((now - prev_start).total_seconds() // 60))
                dur_str = _format_duration(total_mins)
                await send_tg(
                    f"✅ <b>Отбой воздушной тревоги</b> ({now_str}, длилась {dur_str})"
                )
            else:
                await send_tg(f"✅ <b>Отбой воздушной тревоги</b> ({now_str})")
