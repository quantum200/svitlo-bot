import asyncio
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
import state
from config import DATABASE_URL, DB_PATH, ESP_TIMEOUT_SECONDS, TZ

try:
    from psycopg_pool import ConnectionPool
except ImportError:
    ConnectionPool = None

_pg_pool: Any = None
_db_ready: bool = False


def is_postgres() -> bool:
    return bool(DATABASE_URL and DATABASE_URL.startswith("postgresql://"))


def storage_backend_name() -> str:
    return "postgres" if is_postgres() else "sqlite"


def is_db_ready() -> bool:
    return _db_ready


def _to_tz_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=TZ)
        return value.astimezone(TZ)
    if isinstance(value, str):
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    return None


def _parse_slots(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, list):
                return [str(item) for item in loaded]
        except Exception:
            return []
    return []


def _get_pg_pool():
    global _pg_pool
    if _pg_pool is None:
        if ConnectionPool is None:
            raise RuntimeError("psycopg[binary,pool] is required when DATABASE_URL is set")
        _pg_pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=0,
            max_size=5,
            max_idle=60,
            reconnect_timeout=30,
            timeout=15,
            open=False,
            check=ConnectionPool.check_connection,
            kwargs={
                "prepare_threshold": None,
                "connect_timeout": 10,
            },
        )
        _pg_pool.open()
    return _pg_pool


@contextmanager
def _pg_connection():
    pool = _get_pg_pool()
    with pool.connection() as conn:
        yield conn


@contextmanager
def _sqlite_connection():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    try:
        yield conn
    finally:
        conn.close()


def init_db_sync() -> None:
    global _db_ready
    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS outages (
                        id BIGSERIAL PRIMARY KEY,
                        start_time TIMESTAMPTZ NOT NULL,
                        end_time TIMESTAMPTZ,
                        source TEXT NOT NULL DEFAULT 'esp',
                        message_id BIGINT,
                        house_message_id BIGINT
                    )
                    """
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_outages_start_time"
                    " ON outages (start_time DESC)"
                )
                cur.execute(
                    "CREATE INDEX IF NOT EXISTS idx_outages_end_time"
                    " ON outages (end_time DESC)"
                )
                cur.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_outages_single_active"
                    " ON outages ((1)) WHERE end_time IS NULL"
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schedules (
                        date_key TEXT PRIMARY KEY,
                        status TEXT NOT NULL,
                        slots JSONB NOT NULL,
                        payload_hash TEXT NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS bot_state (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sent_warnings (
                        warn_key TEXT PRIMARY KEY,
                        sent_at TIMESTAMPTZ NOT NULL
                    )
                    """
                )
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    start_time TEXT NOT NULL,
                    end_time TEXT,
                    source TEXT NOT NULL DEFAULT 'esp',
                    message_id INTEGER,
                    house_message_id INTEGER
                )
                """
            )
            cur = conn.execute("PRAGMA table_info(outages)")
            existing_cols = {row[1] for row in cur.fetchall()}
            if "source" not in existing_cols:
                conn.execute("ALTER TABLE outages ADD COLUMN source TEXT NOT NULL DEFAULT 'esp'")
            if "house_message_id" not in existing_cols:
                conn.execute("ALTER TABLE outages ADD COLUMN house_message_id INTEGER")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outages_start_time"
                " ON outages (start_time DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outages_end_time"
                " ON outages (end_time DESC)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_outages_single_active"
                " ON outages (COALESCE(end_time, '__ACTIVE__')) WHERE end_time IS NULL"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schedules (
                    date_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    slots TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bot_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS sent_warnings (
                    warn_key TEXT PRIMARY KEY,
                    sent_at TEXT NOT NULL
                )
                """
            )
            conn.commit()
    _db_ready = True


def close_db_sync() -> None:
    global _pg_pool, _db_ready
    if _pg_pool is not None:
        _pg_pool.close()
        _pg_pool = None
    _db_ready = False


def hydrate_state_sync() -> None:
    now = datetime.now(TZ)
    min_schedule_date = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    min_warning_time = now - timedelta(days=3)

    active_row = None
    last_end_row = None
    schedule_rows = []
    warning_rows = []
    state_rows = []

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, start_time, source FROM outages WHERE end_time IS NULL"
                    " ORDER BY id DESC LIMIT 1"
                )
                active_row = cur.fetchone()
                cur.execute(
                    "SELECT end_time FROM outages WHERE end_time IS NOT NULL"
                    " ORDER BY end_time DESC LIMIT 1"
                )
                last_end_row = cur.fetchone()
                cur.execute(
                    "SELECT date_key, status, slots, payload_hash FROM schedules"
                    " WHERE date_key >= %s",
                    (min_schedule_date,),
                )
                schedule_rows = cur.fetchall()
                cur.execute(
                    "SELECT warn_key FROM sent_warnings WHERE sent_at >= %s",
                    (min_warning_time,),
                )
                warning_rows = cur.fetchall()
                cur.execute("SELECT key, value FROM bot_state")
                state_rows = cur.fetchall()
    else:
        with _sqlite_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT id, start_time, source FROM outages WHERE end_time IS NULL"
                " ORDER BY id DESC LIMIT 1"
            )
            active_row = cur.fetchone()
            cur.execute(
                "SELECT end_time FROM outages WHERE end_time IS NOT NULL"
                " ORDER BY end_time DESC LIMIT 1"
            )
            last_end_row = cur.fetchone()
            cur.execute(
                "SELECT date_key, status, slots, payload_hash FROM schedules"
                " WHERE date_key >= ?",
                (min_schedule_date,),
            )
            schedule_rows = cur.fetchall()
            cur.execute(
                "SELECT warn_key FROM sent_warnings WHERE sent_at >= ?",
                (min_warning_time.isoformat(),),
            )
            warning_rows = cur.fetchall()
            cur.execute("SELECT key, value FROM bot_state")
            state_rows = cur.fetchall()

    if active_row:
        start_dt = _to_tz_datetime(active_row[1])
        row_source = str(active_row[2] or "esp") if len(active_row) > 2 else "esp"
        state.active_outage = (
            state.ActiveOutage(
                id=int(active_row[0]),
                start_time=start_dt,
                source=row_source,
            )
            if start_dt
            else None
        )
    else:
        state.active_outage = None

    state.last_completed_outage_end = (
        _to_tz_datetime(last_end_row[0]) if last_end_row else None
    )

    state.schedules.clear()
    for date_key, status, raw_slots, payload_hash in schedule_rows:
        state.schedules[str(date_key)] = state.ScheduleRecord(
            date_key=str(date_key),
            status=str(status),
            slots=_parse_slots(raw_slots),
            payload_hash=str(payload_hash),
        )

    state.sent_warnings.clear()
    for (warn_key,) in warning_rows:
        state.sent_warnings.add(str(warn_key))

    kv = {str(k): str(v) for k, v in state_rows}

    saved_alert_status = kv.get("last_alert_status")
    state.last_alert_status = saved_alert_status if saved_alert_status in ("AIR", "NONE") else None
    if state.last_alert_status == "AIR":
        state.alert_start_time = _to_tz_datetime(kv.get("alert_start_time"))
    else:
        state.alert_start_time = None

    saved_ping = _to_tz_datetime(kv.get("last_esp_ping"))
    if saved_ping is not None:
        state.esp_seen = True
        if state.active_outage is None:
            age = (now - saved_ping).total_seconds()
            recent_window = max(ESP_TIMEOUT_SECONDS * 3, 180)
            state.last_esp_ping = saved_ping if 0 <= age <= recent_window else now
        else:
            state.last_esp_ping = saved_ping
    else:
        state.esp_seen = False
        state.last_esp_ping = None

    state.manual_daily_minutes.clear()
    prefix = "manual_daily_minutes:"
    for key, val in kv.items():
        if key.startswith(prefix):
            date_part = key[len(prefix):]
            if date_part >= min_schedule_date:
                try:
                    state.manual_daily_minutes[date_part] = int(val)
                except ValueError:
                    continue


def open_outage_if_none_sync(start_time: datetime, source: str = "esp") -> int | None:
    start_tz = start_time.astimezone(TZ)
    outage_id: int | None = None

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO outages (start_time, source)"
                    " VALUES (%s, %s)"
                    " ON CONFLICT DO NOTHING"
                    " RETURNING id",
                    (start_tz, source),
                )
                row = cur.fetchone()
                if row:
                    outage_id = int(row[0])
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
            )
            if cur.fetchone() is None:
                cur.execute(
                    "INSERT INTO outages (start_time, source) VALUES (?, ?)",
                    (start_tz.isoformat(), source),
                )
                outage_id = int(cur.lastrowid)
            conn.commit()

    if outage_id is not None:
        state.active_outage = state.ActiveOutage(
            id=outage_id,
            start_time=start_tz,
            source=source,
        )
    return outage_id


def update_outage_messages_sync(
    outage_id: int,
    message_id: int | None,
    house_message_id: int | None,
) -> None:
    if message_id is None and house_message_id is None:
        return
    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE outages SET message_id = %s, house_message_id = %s WHERE id = %s",
                    (message_id, house_message_id, outage_id),
                )
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute(
                "UPDATE outages SET message_id = ?, house_message_id = ? WHERE id = ?",
                (message_id, house_message_id, outage_id),
            )
            conn.commit()


def close_active_outage_sync(end_time: datetime) -> tuple[int, datetime] | None:
    end_tz = end_time.astimezone(TZ)
    closed: tuple[int, datetime] | None = None

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE outages
                    SET end_time = %s
                    WHERE id = (
                        SELECT id FROM outages
                        WHERE end_time IS NULL
                        ORDER BY id DESC
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                    )
                    RETURNING id, start_time
                    """,
                    (end_tz,),
                )
                row = cur.fetchone()
                if row:
                    start_dt = _to_tz_datetime(row[1])
                    if start_dt is not None:
                        closed = (int(row[0]), start_dt)
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute(
                "SELECT id, start_time FROM outages WHERE end_time IS NULL"
                " ORDER BY id DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row:
                start_dt = _to_tz_datetime(row[1])
                cur.execute(
                    "UPDATE outages SET end_time = ? WHERE id = ?",
                    (end_tz.isoformat(), row[0]),
                )
                if start_dt is not None:
                    closed = (int(row[0]), start_dt)
            conn.commit()

    if closed is not None:
        state.active_outage = None
        if (
            state.last_completed_outage_end is None
            or end_tz > state.last_completed_outage_end
        ):
            state.last_completed_outage_end = end_tz
    return closed


def update_last_outage_end_sync(
    end_time: datetime,
    outage_id: int | None = None,
) -> tuple[int, datetime, datetime] | None:
    end_tz = end_time.astimezone(TZ)
    updated: tuple[int, datetime, datetime] | None = None

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                if outage_id is not None:
                    cur.execute(
                        "SELECT id, start_time FROM outages WHERE id = %s FOR UPDATE",
                        (outage_id,),
                    )
                else:
                    cur.execute(
                        "SELECT id, start_time FROM outages"
                        " ORDER BY start_time DESC, id DESC LIMIT 1 FOR UPDATE"
                    )
                row = cur.fetchone()
                if row:
                    target_id = int(row[0])
                    start_dt = _to_tz_datetime(row[1])
                    if start_dt is not None:
                        if end_tz < start_dt:
                            raise ValueError("end_time cannot be earlier than start_time")
                        cur.execute(
                            "UPDATE outages SET end_time = %s WHERE id = %s",
                            (end_tz, target_id),
                        )
                        updated = (target_id, start_dt, end_tz)
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            if outage_id is not None:
                cur.execute(
                    "SELECT id, start_time FROM outages WHERE id = ?",
                    (outage_id,),
                )
            else:
                cur.execute(
                    "SELECT id, start_time FROM outages"
                    " ORDER BY start_time DESC, id DESC LIMIT 1"
                )
            row = cur.fetchone()
            if row:
                target_id = int(row[0])
                start_dt = _to_tz_datetime(row[1])
                if start_dt is not None:
                    if end_tz < start_dt:
                        raise ValueError("end_time cannot be earlier than start_time")
                    cur.execute(
                        "UPDATE outages SET end_time = ? WHERE id = ?",
                        (end_tz.isoformat(), target_id),
                    )
                    updated = (target_id, start_dt, end_tz)
            conn.commit()

    if updated is not None:
        hydrate_state_sync()
    return updated


def _select_deletable_outages(
    candidates: list[tuple],
    now: datetime,
    outage_id: int | None,
    limit: int,
    max_minutes: int,
) -> tuple[list[int], list[dict[str, Any]]]:
    target_ids: list[int] = []
    deleted: list[dict[str, Any]] = []
    for row in candidates:
        row_id = int(row[0])
        s_dt = _to_tz_datetime(row[1])
        e_dt = _to_tz_datetime(row[2])
        if s_dt is None:
            continue
        effective_end = e_dt or now
        dur_min = max(0, int((effective_end - s_dt).total_seconds() // 60))
        if outage_id is None and dur_min > max_minutes:
            continue
        target_ids.append(row_id)
        deleted.append(
            {
                "id": row_id,
                "start_time": s_dt.isoformat(),
                "end_time": e_dt.isoformat() if e_dt else None,
                "duration_minutes": dur_min,
                "source": str(row[3] or "esp"),
            }
        )
        if outage_id is None and len(target_ids) >= limit:
            break
    return target_ids, deleted


def delete_outages_sync(
    outage_id: int | None = None,
    limit: int = 1,
    max_minutes: int = 15,
) -> list[dict[str, Any]]:
    now = datetime.now(TZ)
    deleted: list[dict[str, Any]] = []

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                if outage_id is not None:
                    cur.execute(
                        "SELECT id, start_time, end_time, source FROM outages"
                        " WHERE id = %s FOR UPDATE",
                        (outage_id,),
                    )
                else:
                    cur.execute(
                        "SELECT id, start_time, end_time, source FROM outages"
                        " WHERE end_time IS NOT NULL"
                        " ORDER BY start_time DESC, id DESC LIMIT 10 FOR UPDATE"
                    )
                target_ids, deleted = _select_deletable_outages(
                    cur.fetchall(), now, outage_id, limit, max_minutes
                )
                if target_ids:
                    cur.execute(
                        "DELETE FROM outages WHERE id = ANY(%s)",
                        (target_ids,),
                    )
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            if outage_id is not None:
                cur.execute(
                    "SELECT id, start_time, end_time, source FROM outages WHERE id = ?",
                    (outage_id,),
                )
            else:
                cur.execute(
                    "SELECT id, start_time, end_time, source FROM outages"
                    " WHERE end_time IS NOT NULL"
                    " ORDER BY start_time DESC, id DESC LIMIT 10"
                )
            target_ids, deleted = _select_deletable_outages(
                cur.fetchall(), now, outage_id, limit, max_minutes
            )
            for row_id in target_ids:
                cur.execute("DELETE FROM outages WHERE id = ?", (row_id,))
            conn.commit()

    if deleted:
        hydrate_state_sync()
    return deleted


def cancel_active_outage_sync() -> tuple[int, datetime, str, int | None, int | None] | None:
    cancelled: tuple[int, datetime, str, int | None, int | None] | None = None

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM outages
                    WHERE id = (
                        SELECT id FROM outages
                        WHERE end_time IS NULL
                        ORDER BY id DESC
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                    )
                    RETURNING id, start_time, source, message_id, house_message_id
                    """
                )
                row = cur.fetchone()
                if row:
                    start_dt = _to_tz_datetime(row[1])
                    if start_dt is not None:
                        cancelled = (
                            int(row[0]),
                            start_dt,
                            str(row[2] or "esp"),
                            int(row[3]) if row[3] is not None else None,
                            int(row[4]) if row[4] is not None else None,
                        )
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute(
                "SELECT id, start_time, source, message_id, house_message_id"
                " FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
            )
            row = cur.fetchone()
            if row:
                start_dt = _to_tz_datetime(row[1])
                cur.execute("DELETE FROM outages WHERE id = ?", (row[0],))
                if start_dt is not None:
                    cancelled = (
                        int(row[0]),
                        start_dt,
                        str(row[2] or "esp"),
                        int(row[3]) if row[3] is not None else None,
                        int(row[4]) if row[4] is not None else None,
                    )
            conn.commit()

    if cancelled is not None:
        hydrate_state_sync()
    return cancelled


def set_active_outage_start_sync(start_time: datetime) -> tuple[str, int]:
    start_tz = start_time.astimezone(TZ)
    action = "inserted"
    outage_id = 0

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM outages WHERE end_time IS NULL"
                    " ORDER BY id DESC LIMIT 1 FOR UPDATE"
                )
                active = cur.fetchone()
                if active:
                    outage_id = int(active[0])
                    cur.execute(
                        "UPDATE outages SET start_time = %s, source = 'manual' WHERE id = %s",
                        (start_tz, outage_id),
                    )
                    action = "updated"
                else:
                    cur.execute(
                        "INSERT INTO outages (start_time, source)"
                        " VALUES (%s, 'manual') RETURNING id",
                        (start_tz,),
                    )
                    outage_id = int(cur.fetchone()[0])
                    action = "inserted"
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute(
                "SELECT id FROM outages WHERE end_time IS NULL ORDER BY id DESC LIMIT 1"
            )
            active = cur.fetchone()
            if active:
                outage_id = int(active[0])
                cur.execute(
                    "UPDATE outages SET start_time = ?, source = 'manual' WHERE id = ?",
                    (start_tz.isoformat(), outage_id),
                )
                action = "updated"
            else:
                cur.execute(
                    "INSERT INTO outages (start_time, source) VALUES (?, 'manual')",
                    (start_tz.isoformat(),),
                )
                outage_id = int(cur.lastrowid)
                action = "inserted"
            conn.commit()

    state.active_outage = state.ActiveOutage(
        id=outage_id,
        start_time=start_tz,
        source="manual",
    )
    return action, outage_id


def get_outages_overlapping_range_sync(
    range_start: datetime,
    range_end: datetime,
) -> list[tuple[int, datetime, datetime | None, str]]:
    start_tz = range_start.astimezone(TZ)
    end_tz = range_end.astimezone(TZ)
    rows = []

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, start_time, end_time, source
                    FROM outages
                    WHERE start_time < %s AND (end_time IS NULL OR end_time > %s)
                    ORDER BY start_time ASC
                    """,
                    (end_tz, start_tz),
                )
                rows = cur.fetchall()
    else:
        with _sqlite_connection() as conn:
            cur = conn.cursor()
            cur.execute("SELECT id, start_time, end_time, source FROM outages ORDER BY start_time ASC")
            raw_rows = cur.fetchall()
            for row in raw_rows:
                s_dt = _to_tz_datetime(row[1])
                e_dt = _to_tz_datetime(row[2])
                if s_dt is None:
                    continue
                if s_dt < end_tz and (e_dt is None or e_dt > start_tz):
                    rows.append((row[0], s_dt, e_dt, row[3]))

    result: list[tuple[int, datetime, datetime | None, str]] = []
    for row in rows:
        s_dt = _to_tz_datetime(row[1])
        e_dt = _to_tz_datetime(row[2])
        if s_dt is not None:
            result.append((int(row[0]), s_dt, e_dt, str(row[3] or "esp")))
    return result


def get_outages_history_sync(days: int = 7) -> list[dict[str, Any]]:
    now = datetime.now(TZ)
    since = now - timedelta(days=days) if days > 0 else None
    rows = []

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                if since is not None:
                    cur.execute(
                        """
                        SELECT id, start_time, end_time, source
                        FROM outages
                        WHERE end_time IS NULL OR end_time >= %s
                        ORDER BY start_time DESC
                        """,
                        (since,),
                    )
                else:
                    cur.execute(
                        "SELECT id, start_time, end_time, source FROM outages"
                        " ORDER BY start_time DESC"
                    )
                rows = cur.fetchall()
    else:
        with _sqlite_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT id, start_time, end_time, source FROM outages ORDER BY start_time DESC"
            )
            for row in cur.fetchall():
                s_dt = _to_tz_datetime(row[1])
                e_dt = _to_tz_datetime(row[2])
                if s_dt is None:
                    continue
                if since is not None and e_dt is not None and e_dt < since:
                    continue
                rows.append((row[0], s_dt, e_dt, row[3]))

    items: list[dict[str, Any]] = []
    for outage_id, raw_start, raw_end, source in rows:
        s_dt = _to_tz_datetime(raw_start)
        e_dt = _to_tz_datetime(raw_end)
        if s_dt is None:
            continue
        effective_end = e_dt or now
        duration_minutes = max(0, int((effective_end - s_dt).total_seconds() // 60))
        items.append(
            {
                "id": int(outage_id),
                "start_time": s_dt.isoformat(),
                "end_time": e_dt.isoformat() if e_dt else None,
                "duration_minutes": duration_minutes,
                "source": str(source or "esp"),
            }
        )
    return items


def import_outages_sync(records: list[dict[str, Any]]) -> dict[str, int]:
    inserted = 0
    skipped = 0

    existing = get_outages_history_sync(days=0)
    existing_starts = [
        _to_tz_datetime(item["start_time"]) for item in existing if item.get("start_time")
    ]
    has_active = any(item["end_time"] is None for item in existing)

    parsed_records: list[tuple[datetime, datetime | None, str]] = []
    for item in records:
        s_dt = _to_tz_datetime(item.get("start_time"))
        e_dt = _to_tz_datetime(item.get("end_time"))
        source = str(item.get("source") or "import")
        if s_dt is None:
            skipped += 1
            continue
        if e_dt is not None and e_dt < s_dt:
            skipped += 1
            continue
        parsed_records.append((s_dt, e_dt, source))

    parsed_records.sort(key=lambda pair: pair[0])

    for s_dt, e_dt, source in parsed_records:
        is_duplicate = any(
            ex is not None and abs((s_dt - ex).total_seconds()) <= 60
            for ex in existing_starts
        )
        if is_duplicate:
            skipped += 1
            continue
        if e_dt is None and has_active:
            skipped += 1
            continue

        if is_postgres():
            with _pg_connection() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO outages (start_time, end_time, source)"
                        " VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (s_dt, e_dt, source),
                    )
                    if cur.rowcount > 0:
                        inserted += 1
                        existing_starts.append(s_dt)
                        if e_dt is None:
                            has_active = True
                    else:
                        skipped += 1
                conn.commit()
        else:
            with _sqlite_connection() as conn:
                cur = conn.cursor()
                cur.execute(
                    "INSERT OR IGNORE INTO outages (start_time, end_time, source)"
                    " VALUES (?, ?, ?)",
                    (s_dt.isoformat(), e_dt.isoformat() if e_dt else None, source),
                )
                if cur.rowcount > 0:
                    inserted += 1
                    existing_starts.append(s_dt)
                    if e_dt is None:
                        has_active = True
                else:
                    skipped += 1
                conn.commit()

    hydrate_state_sync()
    return {"inserted": inserted, "skipped": skipped}


def save_schedule_sync(
    date_key: str,
    status: str,
    slots: list[str],
    payload_hash: str,
) -> None:
    now = datetime.now(TZ)
    cutoff_date = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    slots_json = json.dumps(slots, ensure_ascii=False)

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO schedules (date_key, status, slots, payload_hash, updated_at)
                    VALUES (%s, %s, %s::jsonb, %s, %s)
                    ON CONFLICT (date_key) DO UPDATE SET
                        status = EXCLUDED.status,
                        slots = EXCLUDED.slots,
                        payload_hash = EXCLUDED.payload_hash,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (date_key, status, slots_json, payload_hash, now),
                )
                cur.execute("DELETE FROM schedules WHERE date_key < %s", (cutoff_date,))
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute(
                """
                INSERT INTO schedules (date_key, status, slots, payload_hash, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(date_key) DO UPDATE SET
                    status = excluded.status,
                    slots = excluded.slots,
                    payload_hash = excluded.payload_hash,
                    updated_at = excluded.updated_at
                """,
                (date_key, status, slots_json, payload_hash, now.isoformat()),
            )
            conn.execute("DELETE FROM schedules WHERE date_key < ?", (cutoff_date,))
            conn.commit()

    state.schedules[date_key] = state.ScheduleRecord(
        date_key=date_key,
        status=status,
        slots=list(slots),
        payload_hash=payload_hash,
    )
    stale_keys = [k for k in state.schedules if k < cutoff_date]
    for k in stale_keys:
        state.schedules.pop(k, None)


def load_schedule(date_key: str | None = None) -> list[str]:
    key = date_key or datetime.now(TZ).strftime("%Y-%m-%d")
    record = state.schedules.get(key)
    return list(record.slots) if record else []


def get_schedule_record(date_key: str | None = None) -> state.ScheduleRecord | None:
    key = date_key or datetime.now(TZ).strftime("%Y-%m-%d")
    return state.schedules.get(key)


def mark_warning_sent_sync(warn_key: str) -> None:
    now = datetime.now(TZ)
    cutoff = now - timedelta(days=7)

    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sent_warnings (warn_key, sent_at)
                    VALUES (%s, %s)
                    ON CONFLICT (warn_key) DO NOTHING
                    """,
                    (warn_key, now),
                )
                cur.execute("DELETE FROM sent_warnings WHERE sent_at < %s", (cutoff,))
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sent_warnings (warn_key, sent_at) VALUES (?, ?)",
                (warn_key, now.isoformat()),
            )
            conn.execute(
                "DELETE FROM sent_warnings WHERE sent_at < ?",
                (cutoff.isoformat(),),
            )
            conn.commit()

    state.sent_warnings.add(warn_key)
    cutoff_prefix = cutoff.strftime("%Y-%m-%d")
    stale = {k for k in state.sent_warnings if k[:10] < cutoff_prefix}
    state.sent_warnings.difference_update(stale)


def set_bot_state_sync(key: str, value: str) -> None:
    now = datetime.now(TZ)
    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO bot_state (key, value, updated_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (key) DO UPDATE SET
                        value = EXCLUDED.value,
                        updated_at = EXCLUDED.updated_at
                    """,
                    (key, value, now),
                )
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute(
                """
                INSERT INTO bot_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, value, now.isoformat()),
            )
            conn.commit()


def delete_bot_state_sync(key: str) -> None:
    if is_postgres():
        with _pg_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM bot_state WHERE key = %s", (key,))
            conn.commit()
    else:
        with _sqlite_connection() as conn:
            conn.execute("DELETE FROM bot_state WHERE key = ?", (key,))
            conn.commit()


def set_manual_daily_minutes_sync(date_key: str, minutes: int | None) -> int | None:
    db_key = f"manual_daily_minutes:{date_key}"
    if minutes is None or minutes < 0:
        delete_bot_state_sync(db_key)
        state.manual_daily_minutes.pop(date_key, None)
        return None
    set_bot_state_sync(db_key, str(minutes))
    state.manual_daily_minutes[date_key] = minutes
    return minutes


async def init_db() -> None:
    await asyncio.to_thread(init_db_sync)


async def close_db() -> None:
    await asyncio.to_thread(close_db_sync)


async def hydrate_state() -> None:
    await asyncio.to_thread(hydrate_state_sync)


async def open_outage_if_none(start_time: datetime, source: str = "esp") -> int | None:
    return await asyncio.to_thread(open_outage_if_none_sync, start_time, source)


async def update_outage_messages(
    outage_id: int,
    message_id: int | None,
    house_message_id: int | None,
) -> None:
    await asyncio.to_thread(
        update_outage_messages_sync, outage_id, message_id, house_message_id
    )


async def close_active_outage(end_time: datetime) -> tuple[int, datetime] | None:
    return await asyncio.to_thread(close_active_outage_sync, end_time)


async def cancel_active_outage() -> tuple[int, datetime, str, int | None, int | None] | None:
    return await asyncio.to_thread(cancel_active_outage_sync)


async def set_active_outage_start(start_time: datetime) -> tuple[str, int]:
    return await asyncio.to_thread(set_active_outage_start_sync, start_time)


async def update_last_outage_end(
    end_time: datetime,
    outage_id: int | None = None,
) -> tuple[int, datetime, datetime] | None:
    return await asyncio.to_thread(update_last_outage_end_sync, end_time, outage_id)


async def delete_outages(
    outage_id: int | None = None,
    limit: int = 1,
    max_minutes: int = 15,
) -> list[dict[str, Any]]:
    return await asyncio.to_thread(delete_outages_sync, outage_id, limit, max_minutes)


async def get_outages_overlapping_range(
    range_start: datetime,
    range_end: datetime,
) -> list[tuple[int, datetime, datetime | None, str]]:
    return await asyncio.to_thread(
        get_outages_overlapping_range_sync, range_start, range_end
    )


async def get_outages_history(days: int = 7) -> list[dict[str, Any]]:
    return await asyncio.to_thread(get_outages_history_sync, days)


async def import_outages(records: list[dict[str, Any]]) -> dict[str, int]:
    return await asyncio.to_thread(import_outages_sync, records)


async def save_schedule(
    date_key: str,
    status: str,
    slots: list[str],
    payload_hash: str,
) -> None:
    await asyncio.to_thread(save_schedule_sync, date_key, status, slots, payload_hash)


async def mark_warning_sent(warn_key: str) -> None:
    await asyncio.to_thread(mark_warning_sent_sync, warn_key)


async def set_bot_state(key: str, value: str) -> None:
    await asyncio.to_thread(set_bot_state_sync, key, value)


async def delete_bot_state(key: str) -> None:
    await asyncio.to_thread(delete_bot_state_sync, key)


async def set_manual_daily_minutes_persisted(
    date_key: str, minutes: int | None
) -> int | None:
    return await asyncio.to_thread(set_manual_daily_minutes_sync, date_key, minutes)
