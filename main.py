from contextlib import asynccontextmanager
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import state
from config import TZ
from routes.alerts import router as alerts_router
from routes.power import router as power_router
from routes.schedule import router as schedule_router
from routes.system import router as system_router
from services.alerts import check_air_raid_alert
from services.http_client import close_http_client, init_http_client
from services.power import check_esp_timeout
from services.schedule import check_schedule_warning, fetch_yasno_schedule
from services.stats import send_daily_report
from storage import close_db, hydrate_state, init_db, set_bot_state

scheduler = AsyncIOScheduler(timezone=TZ)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_http_client()
    await init_db()
    await hydrate_state()

    scheduler.add_job(
        send_daily_report,
        "cron",
        hour=23,
        minute=58,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=300,
    )
    scheduler.add_job(
        check_air_raid_alert,
        "interval",
        seconds=30,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=30,
    )
    scheduler.add_job(
        check_schedule_warning,
        "interval",
        minutes=1,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=60,
    )
    scheduler.add_job(
        fetch_yasno_schedule,
        "interval",
        minutes=5,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=120,
    )
    scheduler.add_job(
        check_esp_timeout,
        "interval",
        seconds=15,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=30,
    )
    scheduler.start()

    try:
        await fetch_yasno_schedule(force_send=False, silent_if_empty=True)
    except Exception as exc:
        print("[STARTUP SCHEDULE FETCH ERROR]", exc)

    try:
        yield
    finally:
        scheduler.shutdown(wait=False)
        if state.last_esp_ping is not None:
            try:
                await set_bot_state("last_esp_ping", state.last_esp_ping.isoformat())
            except Exception as exc:
                print("[SHUTDOWN STATE FLUSH ERROR]", exc)
        await close_http_client()
        await close_db()


app = FastAPI(title="Home Power Monitor Bot", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)

app.include_router(system_router)
app.include_router(power_router)
app.include_router(schedule_router)
app.include_router(alerts_router)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
