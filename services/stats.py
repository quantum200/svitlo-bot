from dataclasses import dataclass
from datetime import datetime
import state
from config import DTEK_GROUP, TZ
from services.schedule import hhmm_to_mins
from services.telegram import send_dual_tg
from storage import (
    get_outages_overlapping_range,
    load_schedule,
    set_manual_daily_minutes_persisted,
)


@dataclass
class DailyStatsSnapshot:
    date_label: str
    hours: int
    minutes: int
    sched_hours: int
    sched_minutes: int
    outage_count: int


async def set_manual_daily_minutes(minutes: int | None) -> tuple[str, int | None]:
    today_key = datetime.now(TZ).strftime("%Y-%m-%d")
    saved = await set_manual_daily_minutes_persisted(today_key, minutes)
    return today_key, saved


def _calc_scheduled_minutes(slots: list[str]) -> int:
    total = 0
    for slot in slots:
        if "-" not in slot:
            continue
        try:
            start_s, end_s = slot.split("-", 1)
            s_min = hhmm_to_mins(start_s, is_end=False)
            e_min = hhmm_to_mins(end_s, is_end=True)
            if e_min > s_min:
                total += e_min - s_min
        except ValueError:
            continue
    return total


async def get_daily_stats_snapshot() -> DailyStatsSnapshot:
    now = datetime.now(TZ)
    today_key = now.strftime("%Y-%m-%d")
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)

    rows = await get_outages_overlapping_range(day_start, now)
    outage_count = len(rows)

    if today_key in state.manual_daily_minutes:
        h, m = divmod(state.manual_daily_minutes[today_key], 60)
    else:
        total_sec = 0
        for _, start_dt, end_dt, _ in rows:
            effective_start = max(start_dt, day_start)
            effective_end = min(end_dt, now) if end_dt is not None else now
            if effective_end > effective_start:
                total_sec += int((effective_end - effective_start).total_seconds())
        h, rem = divmod(total_sec, 3600)
        m = rem // 60

    sched_mins = _calc_scheduled_minutes(load_schedule(today_key))
    sh, sm = divmod(sched_mins, 60)
    return DailyStatsSnapshot(
        date_label=now.strftime("%d.%m.%Y"),
        hours=h,
        minutes=m,
        sched_hours=sh,
        sched_minutes=sm,
        outage_count=outage_count,
    )


def format_daily_report_ru(snapshot: DailyStatsSnapshot) -> str:
    return (
        f"📊 <b>Итоги дня ({snapshot.date_label}):</b>\n"
        f"• Реально без света: <b>{snapshot.hours} ч {snapshot.minutes:02d} мин</b>"
        f" (отключений: {snapshot.outage_count})\n"
        f"• По графику (группа {DTEK_GROUP}): "
        f"<b>{snapshot.sched_hours} ч {snapshot.sched_minutes:02d} мин</b>"
    )


def format_daily_report_uk(snapshot: DailyStatsSnapshot) -> str:
    return (
        f"📊 <b>Підсумки дня ({snapshot.date_label}):</b>\n"
        f"• Фактично без світла: <b>{snapshot.hours} год {snapshot.minutes:02d} хв</b>"
        f" (відключень: {snapshot.outage_count})\n"
        f"• За графіком (група {DTEK_GROUP}): "
        f"<b>{snapshot.sched_hours} год {snapshot.sched_minutes:02d} хв</b>"
    )


async def send_daily_report() -> DailyStatsSnapshot:
    snapshot = await get_daily_stats_snapshot()
    await send_dual_tg(
        format_daily_report_ru(snapshot),
        format_daily_report_uk(snapshot),
    )
    return snapshot
