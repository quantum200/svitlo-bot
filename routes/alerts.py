from fastapi import APIRouter, Depends
from routes.auth import require_secret
from services.alerts import fetch_kdvizh_threat, fetch_kyiv_alert_state
from services.stats import send_daily_report
from services.telegram import send_tg

router = APIRouter()


@router.get("/alert-test", dependencies=[Depends(require_secret)])
async def test_air_raid_alert():
    ok, is_alert, started_at = await fetch_kyiv_alert_state()
    threat = await fetch_kdvizh_threat()

    if not ok:
        status_text = "⚠️ Ошибка запроса к API тревог"
    elif is_alert:
        status_text = f"🚨 ТРЕВОГА ({is_alert})"
    else:
        status_text = "✅ Сейчас тихо"

    threat_text = threat if threat else "в свежих постах @k_dvizh угроз нет"

    await send_tg(
        f"🧪 <b>Проверка модуля тревог:</b>\n"
        f"API: {status_text}\n"
        f"@k_dvizh: {threat_text}"
    )
    return {
        "ok": ok,
        "kyiv_alert_now": is_alert,
        "started_at": started_at.isoformat() if started_at else None,
        "kdvizh_threat": threat,
    }


@router.get("/stats-day", dependencies=[Depends(require_secret)])
async def trigger_daily_stats():
    snapshot = await send_daily_report()
    return {
        "sent": True,
        "date": snapshot.date_label,
        "outage_count": snapshot.outage_count,
        "actual": f"{snapshot.hours}h {snapshot.minutes:02d}m",
        "scheduled": f"{snapshot.sched_hours}h {snapshot.sched_minutes:02d}m",
    }
