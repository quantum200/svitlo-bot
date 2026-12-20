from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from config import TZ
from routes.alerts import router as alerts_router
from routes.power import router as power_router
from routes.schedule import router as schedule_router
from routes.system import router as system_router
from services.alerts import check_air_raid_alert
from services.power import check_esp_timeout
from services.schedule import check_schedule_warning, fetch_yasno_schedule
from services.stats import send_daily_report, send_weekly_report
from storage import init_db, init_schedule

app = FastAPI(title="Home Power Monitor Bot")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)
scheduler = AsyncIOScheduler(timezone=TZ)

app.include_router(system_router)
app.include_router(power_router)
app.include_router(schedule_router)
app.include_router(alerts_router)


@app.on_event("startup")
async def startup_event():
  init_db()
  init_schedule()
  scheduler.add_job(send_daily_report, "cron", hour=23, minute=58)
  scheduler.add_job(
      send_weekly_report, "cron", day_of_week="sun", hour=23, minute=59
  )
  scheduler.add_job(check_air_raid_alert, "interval", seconds=30)
  scheduler.add_job(check_schedule_warning, "interval", minutes=1)
  scheduler.add_job(fetch_yasno_schedule, "interval", minutes=15)
  scheduler.add_job(check_esp_timeout, "interval", seconds=15)
  scheduler.start()
  await fetch_yasno_schedule(force_send=False)


if __name__ == "__main__":
  import uvicorn

  uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)