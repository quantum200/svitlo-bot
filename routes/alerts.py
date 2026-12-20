from fastapi import APIRouter
from services.alerts import fetch_kdvizh_threat, fetch_kyiv_alert_state
from services.stats import send_daily_report, send_weekly_report
from services.telegram import send_tg

router = APIRouter()


@router.get("/alert-test")
async def test_air_raid_alert():
  is_alert = await fetch_kyiv_alert_state()
  threat = await fetch_kdvizh_threat()

  status_text = f"🚨 ТРЕВОГА ({is_alert})" if is_alert else "✅ Сейчас тихо"
  threat_text = threat if threat else "в последних 5 постах @k_dvizh угроз нет"

  await send_tg(
      f"🧪 <b>Проверка модуля тревог:</b>\n"
      f"API: {status_text}\n"
      f"@k_dvizh: {threat_text}"
  )
  return {"ok": True, "kyiv_alert_now": is_alert, "kdvizh_threat": threat}


@router.get("/stats-day")
async def trigger_daily_stats():
  await send_daily_report()
  return {"sent": True}


@router.get("/stats")
async def trigger_stats():
  await send_weekly_report()
  return {"sent": True}