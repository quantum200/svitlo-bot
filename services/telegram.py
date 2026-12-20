import httpx
from config import BOT_TOKEN, CHAT_ID, HOUSE_CHAT_ID


async def send_tg(text: str, chat_id: str | None = None) -> int | None:
  target_chat = chat_id or CHAT_ID
  if not BOT_TOKEN or not target_chat:
    print("[WARN] Не заполнены BOT_TOKEN или CHAT_ID")
    return None
  url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
  async with httpx.AsyncClient(timeout=15) as client:
    resp = await client.post(
        url,
        json={"chat_id": target_chat, "text": text, "parse_mode": "HTML"},
    )
    data = resp.json()
    if data.get("ok"):
      return data["result"]["message_id"]
    print("[TG ERROR]", data)
    return None


async def send_dual_tg(ru_text: str, uk_text: str) -> int | None:
  msg_id = await send_tg(ru_text, chat_id=CHAT_ID)
  if HOUSE_CHAT_ID:
    await send_tg(uk_text, chat_id=HOUSE_CHAT_ID)
  return msg_id


async def send_tg_photo(
    photo_bytes: bytes, caption: str, chat_id: str | None = None
) -> int | None:
  target_chat = chat_id or CHAT_ID
  if not BOT_TOKEN or not target_chat:
    return None
  url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
  async with httpx.AsyncClient(timeout=20) as client:
    resp = await client.post(
        url,
        data={"chat_id": target_chat, "caption": caption, "parse_mode": "HTML"},
        files={"photo": ("schedule.png", photo_bytes, "image/png")},
    )
    data = resp.json()
    if data.get("ok"):
      return data["result"]["message_id"]
    print("[TG PHOTO ERROR]", data)
    return None


async def edit_tg(message_id: int, text: str, chat_id: str | None = None):
  target_chat = chat_id or CHAT_ID
  if not BOT_TOKEN or not target_chat or not message_id:
    return
  url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
  async with httpx.AsyncClient(timeout=15) as client:
    await client.post(
        url,
        json={
            "chat_id": target_chat,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
        },
    )