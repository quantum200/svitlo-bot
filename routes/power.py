from datetime import datetime
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
import state
from config import TZ
from routes.auth import assert_secret_value, require_esp_token, require_secret
from services.power import handle_esp_power_return, record_power_off, record_power_on
from services.stats import set_manual_daily_minutes
from storage import (
    delete_outages,
    import_outages,
    set_active_outage_start,
    set_bot_state,
    update_last_outage_end,
)

router = APIRouter()


class PowerEvent(BaseModel):
    status: str
    secret: str | None = None


class OutageImportItem(BaseModel):
    start_time: str
    end_time: str | None = None
    source: str = "import"


class OutageImportPayload(BaseModel):
    records: list[OutageImportItem]
    secret: str | None = None


def _parse_local_datetime(
    time_str: str,
    date_str: str | None,
    now: datetime,
) -> datetime:
    try:
        h, m = map(int, time_str.strip().split(":"))
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
        if date_str:
            y, mo, d = map(int, date_str.strip().split("-"))
            parsed = datetime(y, mo, d, h, m, 0, tzinfo=TZ)
        else:
            parsed = datetime(now.year, now.month, now.day, h, m, 0, tzinfo=TZ)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Format: time=HH:MM (and optional date=YYYY-MM-DD)",
        )

    if parsed > now:
        raise HTTPException(
            status_code=400,
            detail="Timestamp cannot be in the future; pass date=YYYY-MM-DD for yesterday",
        )
    return parsed


@router.post("/esp-ping", dependencies=[Depends(require_esp_token)])
async def esp_ping(boot: int = 0):
    now = datetime.now(TZ)
    first_ping = not state.esp_seen
    state.last_esp_ping = now
    state.esp_seen = True

    if state.active_outage is not None:
        await handle_esp_power_return(now, boot=boot)
    elif first_ping:
        try:
            await set_bot_state("last_esp_ping", now.isoformat())
        except Exception as exc:
            print("[FIRST ESP PING SAVE ERROR]", exc)

    return {"ok": True, "time": now.strftime("%H:%M:%S"), "boot": boot}


@router.post("/power")
async def power_event(
    event: PowerEvent,
    x_secret_key: str | None = Header(default=None, alias="X-Secret-Key"),
):
    assert_secret_value(event.secret, x_secret_key)

    status = event.status.lower().strip()
    if status not in ("off", "on"):
        raise HTTPException(status_code=400, detail="status must be 'on' or 'off'")

    now = datetime.now(TZ)
    if status == "off":
        await record_power_off(now, source="webhook")
    else:
        await record_power_on(now, force_check_db=True)

    return {"ok": True, "received": status}


@router.api_route(
    "/force-on",
    methods=["GET", "POST"],
    dependencies=[Depends(require_secret)],
)
async def force_on(
    time: str | None = None,
    date: str | None = None,
    notify: int = 1,
):
    now = datetime.now(TZ)
    end_dt = _parse_local_datetime(time, date, now) if time else now

    if state.active_outage is not None and end_dt < state.active_outage.start_time:
        raise HTTPException(
            status_code=400,
            detail="time cannot be earlier than active outage start_time",
        )

    closed = await record_power_on(
        end_dt,
        manual_note_ru=" (подтверждено вручную)",
        manual_note_uk=" (підтверджено вручну)",
        force_check_db=True,
        notify=bool(notify),
    )
    return {
        "ok": True,
        "closed": closed,
        "end_time": end_dt.isoformat(),
    }


@router.api_route(
    "/set-daily-minutes",
    methods=["GET", "POST"],
    dependencies=[Depends(require_secret)],
)
async def set_daily_minutes(minutes: int):
    date_key, saved = await set_manual_daily_minutes(minutes)
    if saved is None:
        return {"ok": True, "date": date_key, "mode": "auto"}

    h, m = divmod(saved, 60)
    return {
        "ok": True,
        "date": date_key,
        "minutes": saved,
        "formatted": f"{h} ч {m:02d} мин",
    }


@router.api_route(
    "/set-outage-start",
    methods=["GET", "POST"],
    dependencies=[Depends(require_secret)],
)
async def set_outage_start(time: str, date: str | None = None):
    now = datetime.now(TZ)
    start_dt = _parse_local_datetime(time, date, now)

    action, outage_id = await set_active_outage_start(start_dt)
    return {
        "ok": True,
        "id": outage_id,
        "action": action,
        "start_time": start_dt.isoformat(),
    }


@router.api_route(
    "/set-outage-end",
    methods=["GET", "POST"],
    dependencies=[Depends(require_secret)],
)
async def set_outage_end(
    time: str,
    date: str | None = None,
    outage_id: int | None = None,
):
    now = datetime.now(TZ)
    end_dt = _parse_local_datetime(time, date, now)

    try:
        updated = await update_last_outage_end(end_dt, outage_id=outage_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if updated is None:
        raise HTTPException(status_code=404, detail="Outage record not found")

    target_id, start_dt, saved_end = updated
    duration_minutes = max(0, int((saved_end - start_dt).total_seconds() // 60))
    return {
        "ok": True,
        "id": target_id,
        "start_time": start_dt.isoformat(),
        "end_time": saved_end.isoformat(),
        "duration_minutes": duration_minutes,
    }


@router.api_route(
    "/delete-outage",
    methods=["GET", "POST", "DELETE"],
    dependencies=[Depends(require_secret)],
)
async def delete_outage_route(
    outage_id: int | None = None,
    limit: int = Query(default=1, ge=1, le=5),
    max_minutes: int = Query(default=15, ge=0, le=1440),
):
    deleted = await delete_outages(
        outage_id=outage_id,
        limit=limit,
        max_minutes=max_minutes,
    )
    return {
        "ok": True,
        "deleted_count": len(deleted),
        "deleted": deleted,
        "last_power_on": (
            state.last_completed_outage_end.isoformat()
            if state.last_completed_outage_end
            else None
        ),
    }


@router.post("/api/import-outages")
async def import_outages_route(
    payload: OutageImportPayload,
    x_secret_key: str | None = Header(default=None, alias="X-Secret-Key"),
):
    assert_secret_value(payload.secret, x_secret_key)
    result = await import_outages([item.model_dump() for item in payload.records])
    return {"ok": True, **result}
