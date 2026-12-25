from fastapi import Header, HTTPException, Query
from config import ESP_TOKEN, SECRET_KEY, verify_esp_token, verify_secret


def require_secret(
    secret: str | None = Query(default=None),
    x_secret_key: str | None = Header(default=None, alias="X-Secret-Key"),
) -> None:
    if not SECRET_KEY:
        raise HTTPException(status_code=503, detail="SECRET_KEY is not configured")
    candidate = x_secret_key or secret
    if not verify_secret(candidate):
        raise HTTPException(status_code=403, detail="Invalid secret")


def assert_secret_value(
    body_secret: str | None,
    header_secret: str | None = None,
) -> None:
    if not SECRET_KEY:
        raise HTTPException(status_code=503, detail="SECRET_KEY is not configured")
    candidate = header_secret or body_secret
    if not verify_secret(candidate):
        raise HTTPException(status_code=403, detail="Invalid secret")


def require_esp_token(
    token: str | None = Query(default=None),
    x_esp_token: str | None = Header(default=None, alias="X-ESP-Token"),
) -> None:
    if not ESP_TOKEN:
        raise HTTPException(status_code=503, detail="ESP_TOKEN is not configured")
    candidate = x_esp_token or token
    if not verify_esp_token(candidate):
        raise HTTPException(status_code=403, detail="Invalid token")
