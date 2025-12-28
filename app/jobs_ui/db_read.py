from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from app.utils import fs

ERROR_EVENTS = {
    "job_failed",
    "pipeline_error",
    "stage_fail",
    "job_timeout",
    "job_killed",
}
WARN_EVENTS = {
    "job_retry_scheduled",
    "job_mutex_blocked",
    "job_cancel_requested",
    "job_canceled",
}
STAGE_EVENTS = {"stage_start", "stage_done", "stage_fail"}


def _db_uri(db_path: Path) -> str:
    uri = db_path.resolve().as_uri()
    sep = "&" if "?" in uri else "?"
    return f"{uri}{sep}mode=ro"


def _connect(db_path: Path) -> sqlite3.Connection:
    if not fs.exists(db_path):
        raise FileNotFoundError(f"db not found: {db_path}")
    conn = sqlite3.connect(_db_uri(db_path), uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _row_dicts(rows: Iterable[sqlite3.Row]) -> List[Dict[str, Any]]:
    return [dict(row) for row in rows]


def _parse_json(value: str | None) -> Dict[str, Any]:
    if not value:
        return {}
    try:
        data = json.loads(value)
        return data if isinstance(data, dict) else {"_raw": data}
    except Exception:
        return {"_raw": value}


def _event_level(event_type: str, payload: Dict[str, Any]) -> str:
    if event_type in ERROR_EVENTS:
        return "error"
    if event_type in WARN_EVENTS:
        return "warning"
    if event_type == "pipeline_exit":
        code = payload.get("return_code")
        try:
            if code is not None and int(code) != 0:
                return "error"
        except Exception:
            pass
    return "info"


def get_jobs(
    db_path: Path,
    filters: Dict[str, Any],
    sort: str,
    limit: int,
    offset: int = 0,
) -> List[Dict[str, Any]]:
    clauses = []
    params: List[Any] = []

    statuses = filters.get("status") or []
    if statuses:
        clauses.append(f"status IN ({','.join(['?'] * len(statuses))})")
        params.extend(statuses)

    book_query = (filters.get("book_query") or "").strip()
    if book_query:
        clauses.append("book_name LIKE ?")
        params.append(f"%{book_query}%")

    runner_query = (filters.get("runner_id") or "").strip()
    if runner_query:
        clauses.append("runner_id LIKE ?")
        params.append(f"%{runner_query}%")

    actionable = bool(filters.get("only_actionable"))
    if actionable:
        clauses.append("status='queued'")
        clauses.append("next_run_at <= ?")
        params.append(time.time())

    updated_since = filters.get("updated_since")
    if updated_since:
        clauses.append("updated_at >= ?")
        params.append(float(updated_since))

    order_map = {
        "updated_desc": "updated_at DESC",
        "next_run_asc": "next_run_at ASC",
        "created_desc": "created_at DESC",
        "id_desc": "id DESC",
    }
    order_by = order_map.get(sort, "updated_at DESC")

    where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
    sql = f"SELECT * FROM jobs{where_sql} ORDER BY {order_by} LIMIT ? OFFSET ?"
    params.extend([int(limit), int(offset)])

    conn = _connect(db_path)
    try:
        rows = _row_dicts(conn.execute(sql, params).fetchall())
    finally:
        conn.close()

    for row in rows:
        params_json = row.get("params_json")
        params_data = _parse_json(params_json)
        row["params"] = params_data
        flags = params_data.get("flags") if isinstance(params_data, dict) else {}
        row["prompt_version"] = (flags or {}).get("prompt_version")
    return rows


def get_job(db_path: Path, job_id: int) -> Optional[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    finally:
        conn.close()

    if not row:
        return None
    data = dict(row)
    params_data = _parse_json(data.get("params_json"))
    data["params"] = params_data
    flags = params_data.get("flags") if isinstance(params_data, dict) else {}
    data["prompt_version"] = (flags or {}).get("prompt_version")
    return data


def get_job_events(
    db_path: Path,
    job_id: int,
    limit: int,
    since_ts: float | None = None,
    event_types: List[str] | None = None,
    level: str | None = None,
) -> List[Dict[str, Any]]:
    clauses = ["job_id=?"]
    params: List[Any] = [job_id]

    if since_ts is not None:
        clauses.append("created_at >= ?")
        params.append(float(since_ts))

    requested_types = list(event_types or [])
    if level:
        level = level.lower()
        if level == "error":
            requested_types = list(set(requested_types or ERROR_EVENTS))
            requested_types.append("pipeline_exit")
        elif level == "warning":
            requested_types = list(set(requested_types or WARN_EVENTS))
        elif level == "info":
            requested_types = list(set(requested_types or []) | {"pipeline_start", "pipeline_exit"} | STAGE_EVENTS)

    if requested_types:
        clauses.append(f"event_type IN ({','.join(['?'] * len(requested_types))})")
        params.extend(requested_types)

    where_sql = " WHERE " + " AND ".join(clauses)
    sql = (
        "SELECT id, created_at, event_type, stage_id, payload_json "
        "FROM job_events" + where_sql + " ORDER BY created_at DESC, id DESC LIMIT ?"
    )
    params.append(int(limit))

    conn = _connect(db_path)
    try:
        rows = _row_dicts(conn.execute(sql, params).fetchall())
    finally:
        conn.close()

    events: List[Dict[str, Any]] = []
    for row in rows:
        payload = _parse_json(row.get("payload_json"))
        event_type = row.get("event_type", "")
        level_name = _event_level(event_type, payload)
        if level and level_name != level:
            if not (event_type == "pipeline_exit" and level == "error" and payload.get("return_code") not in (None, 0)):
                continue
        events.append(
            {
                "id": row.get("id"),
                "ts": row.get("created_at"),
                "event_type": event_type,
                "stage_id": row.get("stage_id"),
                "payload": payload,
                "level": level_name,
            }
        )
    return events


def get_worker_events(
    db_path: Path,
    limit: int,
    since_ts: float | None = None,
    worker_id: str | None = None,
    event_types: List[str] | None = None,
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []

    if worker_id:
        clauses.append("worker_id = ?")
        params.append(worker_id)

    if since_ts is not None:
        clauses.append("created_at >= ?")
        params.append(float(since_ts))

    if event_types:
        clauses.append(f"event_type IN ({','.join(['?'] * len(event_types))})")
        params.extend(event_types)

    where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
    sql = (
        "SELECT id, created_at, worker_id, event_type, payload_json "
        "FROM worker_events" + where_sql + " ORDER BY created_at DESC, id DESC LIMIT ?"
    )
    params.append(int(limit))

    conn = _connect(db_path)
    try:
        rows = _row_dicts(conn.execute(sql, params).fetchall())
    except sqlite3.OperationalError as exc:
        raise RuntimeError(str(exc)) from exc
    finally:
        conn.close()

    events: List[Dict[str, Any]] = []
    for row in rows:
        payload = _parse_json(row.get("payload_json"))
        events.append(
            {
                "id": row.get("id"),
                "ts": row.get("created_at"),
                "worker_id": row.get("worker_id"),
                "event_type": row.get("event_type"),
                "payload": payload,
            }
        )
    return events


def get_status_counts(db_path: Path) -> Dict[str, int]:
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT status, COUNT(*) as count FROM jobs GROUP BY status").fetchall()
    finally:
        conn.close()
    return {row["status"]: int(row["count"]) for row in rows}


def get_event_counts(db_path: Path, since_ts: float, event_types: List[str]) -> Dict[str, int]:
    if not event_types:
        return {}
    placeholders = ",".join(["?"] * len(event_types))
    sql = (
        "SELECT event_type, COUNT(*) as count FROM job_events "
        f"WHERE created_at >= ? AND event_type IN ({placeholders}) GROUP BY event_type"
    )
    params: List[Any] = [float(since_ts)] + event_types

    conn = _connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return {row["event_type"]: int(row["count"]) for row in rows}


def get_running_job_for_book(db_path: Path, book_name: str) -> Optional[Dict[str, Any]]:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """
            SELECT id, runner_id, lease_until, updated_at
            FROM jobs
            WHERE book_name=? AND status='running' AND lease_until IS NOT NULL
            ORDER BY lease_until DESC
            LIMIT 1
            """,
            (book_name,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None
