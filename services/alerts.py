import re
from datetime import datetime, timedelta
import state
from config import (
    ALERTS_REGION_UID,
    ALERTS_TOKEN,
    ALERTS_URL,
    ALERT_REGION_NAME,
    ALERT_TYPES_MAP,
    TZ,
)
from services.http_client import get_http_client
from services.telegram import send_tg
from storage import delete_bot_state, set_bot_state

_CLEAR_KEYWORDS = (
    "відбій",
    "отбой",
    "локаційно чисто",
    "чисто по",
    "загрози немає",
    "небезпеки немає",
    "дорозвідк",
)

_MAX_POST_AGE = timedelta(minutes=15)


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


async def fetch_kdvizh_threat() -> str | None:
    client = get_http_client()
    try:
        resp = await client.get("https://t.me/s/k_dvizh", timeout=10.0)
        if resp.status_code != 200:
            return None
        html = resp.text
    except Exception as exc:
        print("[KDVIZH ERROR]", exc)
        return None

    blocks = html.split("tgme_widget_message_wrap")[-6:]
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

        text = re.sub(r"<[^>]+>", " ", text_match.group(1)).lower()
        if any(word in text for word in _CLEAR_KEYWORDS):
            continue

        if "балістик" in text:
            return "🔴 Красный уровень — баллистика"
        if "міг-31" in text or "кинджал" in text:
            return "🔴 Красный уровень — МиГ-31К"
        if "червона" in text or "ракетн" in text:
            return "🔴 Красный уровень — ракетная угроза"
        if "жовта" in text or "дронов" in text or "бпла" in text or "шахед" in text:
            return "🟡 Жёлтый уровень — БпЛА"
    return None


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

            threat = await fetch_kdvizh_threat()
            if threat:
                await send_tg(f"🚨 <b>Воздушная тревога!</b> ({now_str})\n{threat}")
            else:
                await send_tg(f"🚨 <b>{current_alert_info}!</b> ({now_str})")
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
