from datetime import datetime
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from config import CHAT_ID, SECRET_KEY, TZ
from services.schedule import fetch_yasno_schedule
from services.schedule_image import generate_schedule_image
from services.telegram import send_tg_photo
from storage import load_schedule, save_schedule

router = APIRouter()


class ScheduleUpdate(BaseModel):
  slots: list[str]
  secret: str


@router.get("/dtek-check")
async def trigger_dtek_check():
  return await fetch_yasno_schedule(force_send=True)


@router.get("/schedule-img-test")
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
async def update_schedule(data: ScheduleUpdate):
  if data.secret != SECRET_KEY:
    raise HTTPException(status_code=403, detail="Неверный secret")
  save_schedule(data.slots)
  return {"ok": True, "slots": data.slots}