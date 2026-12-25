import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import TZ
from storage import close_db_sync, import_outages_sync, init_db_sync, storage_backend_name

OFF_PATTERN = re.compile(r"(?:Свет пропал|Світло зникло)\s+(?:в|о)\s+(\d{1,2}):(\d{2})")
ON_PATTERN = re.compile(r"(?:Свет дали|Світло з'явилося)\s+(?:в|о)\s+(\d{1,2}):(\d{2})")


def _flatten_tg_text(raw_text) -> str:
    if isinstance(raw_text, str):
        return raw_text
    if isinstance(raw_text, list):
        parts = []
        for item in raw_text:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
        return "".join(parts)
    return ""


def _parse_msg_dt(msg: dict) -> datetime | None:
    unix_ts = msg.get("date_unixtime")
    if unix_ts is not None:
        try:
            return datetime.fromtimestamp(int(unix_ts), TZ)
        except (ValueError, TypeError):
            pass
    raw_date = msg.get("date")
    if isinstance(raw_date, str):
        try:
            dt = datetime.fromisoformat(raw_date)
            return dt.replace(tzinfo=TZ) if dt.tzinfo is None else dt.astimezone(TZ)
        except ValueError:
            pass
    return None


def _apply_hhmm(base_dt: datetime, hh: int, mm: int) -> datetime:
    candidate = base_dt.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if (candidate - base_dt).total_seconds() > 6 * 3600:
        return candidate - timedelta(days=1)
    if (base_dt - candidate).total_seconds() > 18 * 3600:
        return candidate + timedelta(days=1)
    return candidate


def _extract_event(msg: dict, cutoff: datetime | None) -> tuple[str, datetime] | None:
    if msg.get("type") != "message":
        return None
    msg_dt = _parse_msg_dt(msg)
    if msg_dt is None or (cutoff is not None and msg_dt < cutoff):
        return None

    text = _flatten_tg_text(msg.get("text"))
    off_match = OFF_PATTERN.search(text)
    if off_match:
        return "off", _apply_hhmm(msg_dt, int(off_match.group(1)), int(off_match.group(2)))

    on_match = ON_PATTERN.search(text)
    if on_match:
        return "on", _apply_hhmm(msg_dt, int(on_match.group(1)), int(on_match.group(2)))

    return None


def _extract_from_telegram_export(data: dict, days: int) -> list[dict]:
    messages = data.get("messages") or []
    cutoff = datetime.now(TZ) - timedelta(days=days) if days > 0 else None

    records: list[dict] = []
    open_start: datetime | None = None

    for msg in messages:
        event = _extract_event(msg, cutoff)
        if event is None:
            continue
        kind, event_dt = event
        if kind == "off":
            open_start = event_dt
        elif kind == "on" and open_start is not None:
            if event_dt >= open_start:
                records.append(
                    {
                        "start_time": open_start.isoformat(),
                        "end_time": event_dt.isoformat(),
                        "source": "telegram_import",
                    }
                )
            open_start = None

    if open_start is not None:
        records.append(
            {
                "start_time": open_start.isoformat(),
                "end_time": None,
                "source": "telegram_import",
            }
        )
    return records


def _resolve_import_path(raw_path: str) -> Path:
    base_dir = ROOT_DIR.resolve()
    target = (base_dir / raw_path).resolve()
    if not target.is_relative_to(base_dir):
        raise ValueError("Import file must be placed inside the project directory")
    if not target.is_file():
        raise ValueError("Provided path must be an existing JSON file")
    return target


def _load_records(raw_path: str, days: int) -> list[dict]:
    safe_path = _resolve_import_path(raw_path)
    data = json.loads(safe_path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        if "messages" in data:
            return _extract_from_telegram_export(data, days=days)
        if "outages" in data and isinstance(data["outages"], list):
            return data["outages"]
        if "records" in data and isinstance(data["records"], list):
            return data["records"]
    raise ValueError("Unsupported JSON format")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import outage history (JSON list or Telegram Desktop result.json) into database."
    )
    parser.add_argument(
        "file",
        type=str,
        help="Path to JSON file inside the project directory (e.g. result.json)",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=4,
        help="For Telegram export: import messages from the last N days (0 = all)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview parsed outages without writing to the database",
    )
    args = parser.parse_args()

    records = _load_records(args.file, days=args.days)
    print(f"Backend: {storage_backend_name()}")
    print(f"Parsed outages: {len(records)}")
    for item in records:
        print(f"  - {item['start_time']} -> {item.get('end_time') or 'ACTIVE'}")

    if args.dry_run:
        return

    init_db_sync()
    try:
        result = import_outages_sync(records)
        print(f"Done: inserted={result['inserted']}, skipped={result['skipped']}")
    finally:
        close_db_sync()


if __name__ == "__main__":
    main()
