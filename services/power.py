from datetime import datetime
import state
from config import (
    CHAT_ID,
    ESP_TIMEOUT_SECONDS,
    FALSE_OUTAGE_MAX_SECONDS,
    HOUSE_CHAT_ID,
    TZ,
)
from services.schedule import (
    get_expected_power_on_text,
    get_expected_power_on_text_uk,
    get_next_outage_text,
    get_next_outage_text_uk,
)
from services.telegram import delete_tg, send_dual_tg
from storage import (
    cancel_active_outage,
    close_active_outage,
    open_outage_if_none,
    set_bot_state,
    update_outage_messages,
)


def get_power_on_duration_texts(now: datetime) -> tuple[str, str]:
    last_end = state.last_completed_outage_end
    if last_end is None:
        return "", ""
    total_mins = int((now - last_end).total_seconds() // 60)
    if total_mins < 0:
        return "", ""
    h, m = divmod(total_mins, 60)
    return f"\nСвет был: {h} ч {m:02d} мин", f"\nСвітло було: {h} год {m:02d} хв"


async def _delete_outage_messages(
    message_id: int | None,
    house_message_id: int | None,
) -> None:
    if message_id:
        await delete_tg(message_id, chat_id=CHAT_ID)
    if house_message_id and HOUSE_CHAT_ID:
        await delete_tg(house_message_id, chat_id=HOUSE_CHAT_ID)


async def record_power_off(outage_start: datetime, source: str = "esp") -> bool:
    async with state.power_lock:
        if state.active_outage is not None:
            return False

        outage_id = await open_outage_if_none(outage_start, source=source)
        if outage_id is None:
            return False

        if state.last_esp_ping is not None:
            try:
                await set_bot_state("last_esp_ping", state.last_esp_ping.isoformat())
            except Exception as exc:
                print("[STATE SAVE ERROR last_esp_ping]", exc)

    was_on_ru, was_on_uk = get_power_on_duration_texts(outage_start)
    expected_ru = get_expected_power_on_text(outage_start)
    expected_uk = get_expected_power_on_text_uk(outage_start)

    msg_id, house_msg_id = await send_dual_tg(
        f"🔴 <b>Свет пропал</b> в {outage_start.strftime('%H:%M')}"
        f"{was_on_ru}{expected_ru}",
        f"🔴 <b>Світло зникло</b> о {outage_start.strftime('%H:%M')}"
        f"{was_on_uk}{expected_uk}",
    )

    should_delete_sent = False
    async with state.power_lock:
        if state.active_outage is None or state.active_outage.id != outage_id:
            should_delete_sent = True
        else:
            try:
                await update_outage_messages(outage_id, msg_id, house_msg_id)
            except Exception as exc:
                print("[OUTAGE MSG UPDATE ERROR]", exc)

    if should_delete_sent:
        await _delete_outage_messages(msg_id, house_msg_id)
        return False
    return True


async def record_power_on(
    now: datetime,
    manual_note_ru: str = "",
    manual_note_uk: str = "",
    force_check_db: bool = False,
    notify: bool = True,
) -> bool:
    async with state.power_lock:
        if not force_check_db and state.active_outage is None:
            return False

        closed = await close_active_outage(now)
        if closed is None:
            return False

        if state.last_esp_ping is not None and state.last_esp_ping < now:
            state.last_esp_ping = None
        elif state.last_esp_ping is not None:
            try:
                await set_bot_state("last_esp_ping", state.last_esp_ping.isoformat())
            except Exception as exc:
                print("[STATE SAVE ERROR last_esp_ping]", exc)

    if not notify:
        return True

    _, start_dt = closed
    total_mins = max(0, int((now - start_dt).total_seconds() // 60))
    h, m = divmod(total_mins, 60)
    next_ru = get_next_outage_text(now)
    next_uk = get_next_outage_text_uk(now)

    await send_dual_tg(
        f"🟢 <b>Свет дали</b> в {now.strftime('%H:%M')}{manual_note_ru}\n"
        f"Не было: {h} ч {m:02d} мин{next_ru}",
        f"🟢 <b>Світло з'явилося</b> о {now.strftime('%H:%M')}{manual_note_uk}\n"
        f"Не було: {h} год {m:02d} хв{next_uk}",
    )
    return True


async def handle_esp_power_return(now: datetime, boot: int = 0) -> bool:
    cancelled_messages: tuple[int | None, int | None] | None = None

    async with state.power_lock:
        active = state.active_outage
        if active is None:
            return False

        elapsed_sec = max(0, int((now - active.start_time).total_seconds()))
        is_false_outage = active.source == "esp" and (
            boot == 0
            or (FALSE_OUTAGE_MAX_SECONDS > 0 and elapsed_sec <= FALSE_OUTAGE_MAX_SECONDS)
        )
        if is_false_outage:
            cancelled = await cancel_active_outage()
            if cancelled is None:
                return False
            outage_id, _, _, msg_id, house_msg_id = cancelled
            state.last_esp_ping = now
            try:
                await set_bot_state("last_esp_ping", now.isoformat())
            except Exception as exc:
                print("[STATE SAVE ERROR last_esp_ping]", exc)
            print(
                f"[FALSE OUTAGE CANCELLED] id={outage_id} boot={boot}"
                f" elapsed={elapsed_sec}s"
            )
            cancelled_messages = (msg_id, house_msg_id)

    if cancelled_messages is not None:
        await _delete_outage_messages(*cancelled_messages)
        return True

    return await record_power_on(now)


async def check_esp_timeout() -> None:
    if state.last_esp_ping is None or state.active_outage is not None:
        return
    if (
        state.last_completed_outage_end is not None
        and state.last_esp_ping < state.last_completed_outage_end
    ):
        return

    now = datetime.now(TZ)
    elapsed = (now - state.last_esp_ping).total_seconds()
    if elapsed < ESP_TIMEOUT_SECONDS:
        return

    await record_power_off(state.last_esp_ping, source="esp")
