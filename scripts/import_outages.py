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
        candidate -= timedelta(days=1)
    elif (base_dt - candidate).total_seconds() > 18 * 3600:
        candidate += timedelta(days=1)
    return candidate


def _extract_from_telegram_export(data: dict, days: int) -> list[dict]:
    messages = data.get("messages") or []
    cutoff = datetime.now(TZ) - timedelta(days=days) if days > 0 else None

    records: list[dict] = []
    open_start: datetime | None = None

    for msg in messages:
        if msg.get("type") != "message":
            continue
        msg_dt = _parse_msg_dt(msg)
        if msg_dt is None:
            continue
        if cutoff is not None and msg_dt < cutoff:
            continue

        text = _flatten_tg_text(msg.get("text"))
        off_match = OFF_PATTERN.search(text)
        on_match = ON_PATTERN.search(text)

        if off_match:
            hh, mm = int(off_match.group(1)), int(off_match.group(2))
            open_start = _apply_hhmm(msg_dt, hh, mm)
        elif on_match and open_start is not None:
            hh, mm = int(on_match.group(1)), int(on_match.group(2))
            end_dt = _apply_hhmm(msg_dt, hh, mm)
            if end_dt >= open_start:
                records.append(
                    {
                        "start_time": open_start.isoformat(),
                        "end_time": end_dt.isoformat(),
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


def _load_records(file_path: Path, days: int) -> list[dict]:
    data = json.loads(file_path.read_text(encoding="utf-8"))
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
    parser.add_argument("file", type=Path, help="Path to JSON file or Telegram result.json")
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
