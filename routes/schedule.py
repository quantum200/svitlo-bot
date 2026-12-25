from datetime import datetime
from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
from config import CHAT_ID, TZ
from routes.auth import assert_secret_value, require_secret
from services.schedule import fetch_yasno_schedule
from services.schedule_image import generate_schedule_image
from services.telegram import send_tg_photo
from storage import load_schedule, save_schedule

router = APIRouter()


class ScheduleUpdate(BaseModel):
    slots: list[str]
    date: str | None = None
    secret: str | None = None


@router.get("/dtek-check", dependencies=[Depends(require_secret)])
async def trigger_dtek_check():
    return await fetch_yasno_schedule(force_send=True)


@router.get("/schedule-img-test", dependencies=[Depends(require_secret)])
async def test_schedule_image():
    date_str = datetime.now(TZ).strftime("%Y-%m-%d")
    slots = load_schedule(date_str)
    img_bytes = generate_schedule_image(
        date_str, slots, "Графік відключень", lang="uk"
    )
    await send_tg_photo(
        img_bytes, f"🧪 Тест графіка ({date_str})", chat_id=CHAT_ID
    )
    return {"ok": True, "date": date_str, "slots": slots}


@router.post("/schedule")
async def update_schedule(
    data: ScheduleUpdate,
    x_secret_key: str | None = Header(default=None, alias="X-Secret-Key"),
):
    assert_secret_value(data.secret, x_secret_key)
    date_key = (data.date or datetime.now(TZ).strftime("%Y-%m-%d")).strip()
    payload_hash = f"ScheduleApplies|{','.join(data.slots)}"
    await save_schedule(date_key, "ScheduleApplies", data.slots, payload_hash)
    return {"ok": True, "date": date_key, "slots": data.slots}
