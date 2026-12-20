import re
from datetime import datetime
import httpx
import state
from config import ALERTS_REGION_UID, ALERTS_TOKEN, ALERTS_URL, ALERT_TYPES_MAP, TZ
from services.telegram import send_tg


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

  posts = re.findall(
      r'<div class="tgme_widget_message_text[^>]*>(.*?)</div>',
      html,
      re.DOTALL,
  )[-5:]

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
              a
              for a in alerts
              if str(a.get("location_uid")) == str(ALERTS_REGION_UID)
          ]
          if not kyiv_alerts:
            return None
          details = [
              ALERT_TYPES_MAP.get(
                  a.get("alert_type"), a.get("alert_type", "Тревога")
              )
              for a in kyiv_alerts
          ]
          return ", ".join(details)
        else:
          print(f"[ALERTS.IN.UA HTTP {resp.status_code}]", resp.text[:200])
    except Exception as e:
      print("[ALERTS.IN.UA ERROR]", e)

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
  current_alert_info = await fetch_kyiv_alert_state()
  current_status = "AIR" if current_alert_info else "NONE"

  if state.last_alert_status is None:
    state.last_alert_status = current_status
    if current_alert_info:
      state.alert_start_time = datetime.now(TZ)
    return

  if current_status != state.last_alert_status:
    now = datetime.now(TZ)
    now_str = now.strftime("%H:%M")
    if current_status == "AIR":
      state.alert_start_time = now
      threat = await fetch_kdvizh_threat()
      if threat:
        await send_tg(f"🚨 <b>Воздушная тревога!</b> ({now_str})\n{threat}")
      else:
        await send_tg(f"🚨 <b>{current_alert_info}!</b> ({now_str})")
    else:
      if state.alert_start_time:
        total_mins = int((now - state.alert_start_time).total_seconds() // 60)
        dur_str = _format_duration(total_mins)
        await send_tg(
            f"✅ <b>Отбой воздушной тревоги</b> ({now_str}, длилась {dur_str})"
        )
        state.alert_start_time = None
      else:
        await send_tg(f"✅ <b>Отбой воздушной тревоги</b> ({now_str})")
    state.last_alert_status = current_status