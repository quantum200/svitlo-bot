from datetime import datetime
from fastapi import APIRouter, Depends, Query
import state
from config import ALERT_REGION_NAME, DTEK_GROUP, TZ
from routes.auth import require_secret
from services.schedule import get_schedule_summary
from storage import (
    get_outages_history,
    hydrate_state,
    is_db_ready,
    load_schedule,
    storage_backend_name,
)

router = APIRouter()


@router.get("/")
async def healthcheck():
    return {
        "status": "running",
        "storage": storage_backend_name(),
        "db_ready": is_db_ready(),
        "group": DTEK_GROUP,
        "time_kyiv": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "last_esp_ping": (
            state.last_esp_ping.strftime("%Y-%m-%d %H:%M:%S")
            if state.last_esp_ping
            else None
        ),
        "alerts_source": "alerts.in.ua",
        "schedule_slots": load_schedule(),
    }


@router.get("/api/status")
async def get_dashboard_status():
    now = datetime.now(TZ)

    if state.active_outage is not None:
        power_data = {
            "source": "off",
            "isOnline": False,
            "since": state.active_outage.start_time.isoformat(),
        }
    else:
        power_data = {
            "source": "grid",
            "isOnline": True,
            "since": state.last_esp_ping.isoformat() if state.last_esp_ping else None,
        }

    return {
        "power": power_data,
        "schedule": get_schedule_summary(now),
        "alert": {
            "active": state.last_alert_status == "AIR",
            "region": ALERT_REGION_NAME,
            "updatedAt": (
                state.alert_start_time.isoformat()
                if state.alert_start_time
                else now.isoformat()
            ),
        },
    }


@router.get("/api/history")
async def get_dashboard_history(days: int = Query(default=7, ge=1, le=30)):
    outages = await get_outages_history(days=days)
    return {
        "days": days,
        "count": len(outages),
        "outages": outages,
    }


@router.get("/api/export", dependencies=[Depends(require_secret)])
async def export_all_outages():
    outages = await get_outages_history(days=0)
    return {
        "exported_at": datetime.now(TZ).isoformat(),
        "storage": storage_backend_name(),
        "count": len(outages),
        "outages": outages,
    }


@router.api_route(
    "/reload-cache",
    methods=["GET", "POST"],
    dependencies=[Depends(require_secret)],
)
async def reload_cache():
    await hydrate_state()
    return {
        "ok": True,
        "has_active_outage": state.active_outage is not None,
        "schedules_cached": len(state.schedules),
    }
