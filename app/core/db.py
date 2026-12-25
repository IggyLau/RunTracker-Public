"""SQLite storage. One file, no server: easy to back up and to move to Postgres later."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator

from . import config

RUN_TYPES = ("Run", "TrailRun", "VirtualRun")
# Shared SQL condition: runs only. NULL type = rows stored before types were kept, all runs.
_RUN_SQL = "(sport_type IS NULL OR sport_type IN (" + ",".join(f"'{t}'" for t in RUN_TYPES) + "))"


def is_run(row: dict[str, Any]) -> bool:
    return row.get("sport_type") is None or row["sport_type"] in RUN_TYPES


SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_activities (
    id INTEGER PRIMARY KEY,
    start_date_local TEXT NOT NULL,
    name TEXT,
    sport_type TEXT,             -- Run | TrailRun | VirtualRun, or the raw Garmin typeKey for other activities
    workout_type INTEGER,
    distance REAL,
    moving_time INTEGER,
    elapsed_time INTEGER,
    average_heartrate REAL,
    pieces TEXT NOT NULL,        -- derived: [[seconds, metres], ...]
    pieces_source TEXT,          -- NULL for non-runs | laps | streams | autolaps | summary
    hr TEXT,                     -- derived: average heart rate per piece, same order as pieces
    route INTEGER,               -- derived: runs with the same number share a route (no GPS stored)
    cad TEXT,                    -- derived: cadence per piece, steps/min
    alt TEXT,                    -- derived: altitude per piece, metres (not a position)
    elev_gain REAL,              -- metres climbed, from the watch
    zones TEXT,                  -- minutes in Garmin HR zones 1-5 (JSON list)
    aero_te REAL,                -- Garmin aerobic Training Effect (0-5)
    load REAL,                   -- training load: zone minutes x zone number (Edwards TRIMP)
    temp_c REAL, humidity REAL, feels_c REAL,  -- weather during the run (Open-Meteo)
    raw TEXT,                    -- raw Strava JSON, deleted after RAW_RETENTION_DAYS
    fetched_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_start ON run_activities(start_date_local);
CREATE TABLE IF NOT EXISTS health_daily (
    date TEXT PRIMARY KEY,       -- the morning you woke up (YYYY-MM-DD)
    sleep_min REAL, deep_min REAL, rem_min REAL, light_min REAL, awake_min REAL,
    sleep_start TEXT, sleep_end TEXT,
    rhr REAL,                    -- resting heart rate, bpm
    hrv REAL,                    -- average HRV (RMSSD), ms
    spo2 REAL,                   -- average blood oxygen, %
    resp REAL,                   -- breaths per minute
    skin_temp REAL,              -- nightly skin temperature minus baseline, C
    fetched_at INTEGER NOT NULL
);
"""


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        con.executescript(SCHEMA)
        _migrate(con)
        yield con
        con.commit()
    finally:
        con.close()


def _migrate(con: sqlite3.Connection) -> None:
    """Add columns that older databases don't have yet."""
    cols = {r[1] for r in con.execute("PRAGMA table_info(run_activities)")}
    if "hr" not in cols:
        con.execute("ALTER TABLE run_activities ADD COLUMN hr TEXT")
    if "route" not in cols:
        con.execute("ALTER TABLE run_activities ADD COLUMN route INTEGER")
    for col, typ in (("cad", "TEXT"), ("alt", "TEXT"), ("elev_gain", "REAL"), ("zones", "TEXT"), ("aero_te", "REAL"),
                     ("load", "REAL"), ("temp_c", "REAL"), ("humidity", "REAL"), ("feels_c", "REAL")):
        if col not in cols:
            con.execute(f"ALTER TABLE run_activities ADD COLUMN {col} {typ}")


def kv_get(key: str) -> Any:
    with connect() as con:
        row = con.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None


def kv_set(key: str, value: Any) -> None:
    with connect() as con:
        con.execute("INSERT INTO kv(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, json.dumps(value)))


def upsert_run(row: dict[str, Any]) -> None:
    cols = ["id", "start_date_local", "name", "sport_type", "workout_type", "distance", "moving_time",
            "elapsed_time", "average_heartrate", "pieces", "pieces_source", "hr", "cad", "alt", "elev_gain", "raw",
            "fetched_at"]
    vals = [row.get(c) for c in cols]
    with connect() as con:
        con.execute(
            f"INSERT INTO run_activities({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
            f"ON CONFLICT(id) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols[1:])}",
            vals,
        )


def delete_run(activity_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM run_activities WHERE id = ?", (activity_id,))


def _parse(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["pieces"] = json.loads(d["pieces"])
    d.pop("raw", None)
    for k in ("hr", "cad", "alt"):
        d.pop(k, None)
    return d


def _between(start_iso: str, end_iso: str, where: str) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            f"SELECT * FROM run_activities WHERE substr(start_date_local,1,10) BETWEEN ? AND ?{where} "
            "ORDER BY start_date_local", (start_iso, end_iso)).fetchall()
    return [_parse(r) for r in rows]


def activities_between(start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    """Every activity, whatever its type."""
    return _between(start_iso, end_iso, "")


def runs_between(start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    return _between(start_iso, end_iso, f" AND {_RUN_SQL}")


def runs_with_hr(start_iso: str) -> list[dict[str, Any]]:
    """Runs from a date on, with pieces and heart rate parsed (for the progress page)."""
    with connect() as con:
        rows = con.execute(
            "SELECT id, name, start_date_local, distance, moving_time, average_heartrate, pieces, hr, route, "
            "cad, alt, elev_gain, zones, aero_te, load, temp_c, humidity, feels_c "
            "FROM run_activities "
            f"WHERE substr(start_date_local,1,10) >= ? AND {_RUN_SQL} ORDER BY start_date_local",
            (start_iso,),
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["pieces"] = json.loads(d["pieces"])
        for k in ("hr", "cad", "alt", "zones"):
            d[k] = json.loads(d[k]) if d.get(k) else None
        out.append(d)
    return out


def set_routes(routes: dict[int, int | None]) -> None:
    """Store each run's route group number. Non-runs are never touched."""
    with connect() as con:
        con.executemany(f"UPDATE run_activities SET route = ? WHERE id = ? AND {_RUN_SQL}", [(g, i) for i, g in routes.items()])


HEALTH_COLS = ["sleep_min", "deep_min", "rem_min", "light_min", "awake_min", "sleep_start", "sleep_end",
               "rhr", "hrv", "spo2", "resp", "skin_temp"]


def upsert_health(day: str, values: dict[str, Any]) -> None:
    """Merge some health values into one day's row (other columns are kept)."""
    vals = {k: v for k, v in values.items() if k in HEALTH_COLS}
    if not vals:
        return
    cols = list(vals)
    with connect() as con:
        con.execute(
            f"INSERT INTO health_daily(date, {','.join(cols)}, fetched_at) VALUES(?, {','.join('?' * len(cols))}, ?) "
            f"ON CONFLICT(date) DO UPDATE SET {','.join(f'{c}=excluded.{c}' for c in cols)}, fetched_at=excluded.fetched_at",
            [day, *vals.values(), int(time.time())],
        )


def health_between(start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM health_daily WHERE date BETWEEN ? AND ? ORDER BY date",
                           (start_iso, end_iso)).fetchall()
    return [dict(r) for r in rows]


def data_version() -> str:
    """Changes when a run or a night's data changes, not when a sync rewrites the same values."""
    with connect() as con:
        runs = con.execute("SELECT id, name, sport_type, distance, route, load, temp_c FROM run_activities ORDER BY id").fetchall()
        days = con.execute(f"SELECT date, {', '.join(HEALTH_COLS)} FROM health_daily ORDER BY date").fetchall()
    return hashlib.sha256(repr([tuple(r) for r in [*runs, *days]]).encode()).hexdigest()[:16]


EXTRA_COLS = ("zones", "aero_te", "load", "temp_c", "humidity", "feels_c")


def set_extras(extras: dict[int, dict[str, Any]]) -> None:
    """Fill summary-derived columns (zones, load, weather) on runs we already have."""
    with connect() as con:
        for rid, vals in extras.items():
            vals = {k: (json.dumps(v) if k == "zones" else v) for k, v in vals.items() if k in EXTRA_COLS}
            if vals:
                con.execute(f"UPDATE run_activities SET {', '.join(f'{k}=?' for k in vals)} WHERE id=?", [*vals.values(), rid])


def missing_weather_ids() -> set[int]:
    with connect() as con:
        return {r[0] for r in con.execute(f"SELECT id FROM run_activities WHERE {_RUN_SQL} AND (temp_c IS NULL OR load IS NULL)")}


def known_ids() -> set[int]:
    with connect() as con:
        return {r["id"] for r in con.execute("SELECT id FROM run_activities")}


def known_types() -> dict[int, str | None]:
    with connect() as con:
        return {r["id"]: r["sport_type"] for r in con.execute("SELECT id, sport_type FROM run_activities")}


def purge_raw(older_than_days: int) -> int:
    cutoff = int(time.time()) - older_than_days * 86400
    with connect() as con:
        cur = con.execute("UPDATE run_activities SET raw = NULL WHERE raw IS NOT NULL AND fetched_at < ?", (cutoff,))
        return cur.rowcount


def get_activity(activity_id: int) -> dict[str, Any] | None:
    """Any type of activity."""
    with connect() as con:
        r = con.execute("SELECT * FROM run_activities WHERE id = ?", (activity_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["pieces"] = json.loads(d["pieces"])
    for k in ("hr", "cad", "alt", "zones"):
        d[k] = json.loads(d[k]) if d.get(k) else None
    d.pop("raw", None)
    return d


def get_run(activity_id: int) -> dict[str, Any] | None:
    d = get_activity(activity_id)
    return d if d and is_run(d) else None
