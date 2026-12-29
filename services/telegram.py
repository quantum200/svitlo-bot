import asyncio
import httpx
from config import BOT_TOKEN, CHAT_ID, HOUSE_CHAT_ID
from services.http_client import get_http_client

MAX_CAPTION_LENGTH = 1024


async def _post_telegram(
    method: str,
    *,
    json_payload: dict | None = None,
    data_payload: dict | None = None,
    files_payload: dict | None = None,
    timeout: float = 15.0,
) -> dict | None:
    if not BOT_TOKEN:
        print("[WARN] BOT_TOKEN is not configured")
        return None

    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    client = get_http_client()

    for attempt in range(3):
        try:
            resp = await client.post(
                url,
                json=json_payload,
                data=data_payload,
                files=files_payload,
                timeout=timeout,
            )
            if resp.status_code == 429:
                retry_after = 2.0
                try:
                    body = resp.json()
                    retry_after = min(
                        float((body.get("parameters") or {}).get("retry_after", 2)),
                        5.0,
                    )
                except Exception:
                    pass
                if attempt < 2:
                    await asyncio.sleep(retry_after)
                    continue
            if resp.status_code >= 500 and attempt < 2:
                await asyncio.sleep(1.0 * (attempt + 1))
                continue

            data = resp.json()
            if data.get("ok"):
                return data
            print(f"[TG {method} ERROR]", data)
            return None
        except (httpx.HTTPError, ValueError) as exc:
            print(f"[TG {method} EXCEPTION attempt={attempt + 1}]", exc)
            if attempt < 2:
                await asyncio.sleep(1.0 * (attempt + 1))
    return None


async def send_tg(text: str, chat_id: str | None = None) -> int | None:
    target_chat = chat_id or CHAT_ID
    if not BOT_TOKEN or not target_chat:
        print("[WARN] BOT_TOKEN or target chat_id is missing")
        return None

    data = await _post_telegram(
        "sendMessage",
        json_payload={
            "chat_id": target_chat,
            "text": text,
            "parse_mode": "HTML",
        },
        timeout=15.0,
    )
    if not data:
        return None
    return data.get("result", {}).get("message_id")


async def send_dual_tg(ru_text: str, uk_text: str) -> tuple[int | None, int | None]:
    personal_msg_id = await send_tg(ru_text, chat_id=CHAT_ID)
    house_msg_id: int | None = None
    if HOUSE_CHAT_ID:
        house_msg_id = await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)
    return personal_msg_id, house_msg_id


async def send_tg_photo(
    photo_bytes: bytes,
    caption: str,
    chat_id: str | None = None,
) -> int | None:
    target_chat = chat_id or CHAT_ID
    if not BOT_TOKEN or not target_chat:
        return None

    if len(caption) > MAX_CAPTION_LENGTH:
        return await send_tg(caption, chat_id=target_chat)

    data = await _post_telegram(
        "sendPhoto",
        data_payload={
            "chat_id": target_chat,
            "caption": caption,
            "parse_mode": "HTML",
        },
        files_payload={"photo": ("schedule.png", photo_bytes, "image/png")},
        timeout=25.0,
    )
    if data:
        return data.get("result", {}).get("message_id")
    return await send_tg(caption, chat_id=target_chat)


async def edit_tg(
    message_id: int,
    text: str,
    chat_id: str | None = None,
) -> bool:
    target_chat = chat_id or CHAT_ID
    if not BOT_TOKEN or not target_chat or not message_id:
        return False

    data = await _post_telegram(
        "editMessageText",
        json_payload={
            "chat_id": target_chat,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
        },
        timeout=15.0,
    )
    return data is not None


async def delete_tg(
    message_id: int | None,
    chat_id: str | None = None,
) -> bool:
    target_chat = chat_id or CHAT_ID
    if not BOT_TOKEN or not target_chat or not message_id:
        return False

    data = await _post_telegram(
        "deleteMessage",
        json_payload={
            "chat_id": target_chat,
            "message_id": message_id,
        },
        timeout=15.0,
    )
    return data is not None
