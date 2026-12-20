from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from config import SECRET_KEY
from services.schedule import fetch_yasno_schedule
from storage import save_schedule

router = APIRouter()


class ScheduleUpdate(BaseModel):
  slots: list[str]
  secret: str


@router.get("/dtek-check")
async def trigger_dtek_check():
  return await fetch_yasno_schedule(force_send=True)


@router.post("/schedule")
async def update_schedule(data: ScheduleUpdate):
  if data.secret != SECRET_KEY:
    raise HTTPException(status_code=403, detail="Неверный secret")
  save_schedule(data.slots)
  return {"ok": True, "slots": data.slots}