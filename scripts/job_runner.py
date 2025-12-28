"""SQLite-backed job runner with multiprocessing workers and stage events."""

from __future__ import annotations

import argparse
import json
import os
import queue
import sqlite3
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import multiprocessing as mp

from app.utils import fs, resolver
from app.utils.pipeline_flags import SKIP_FLAG_MAP
from app.utils.run_ids import sanitize_run_id
from scripts.run_pipeline import PipelineCanceled, run_pipeline


JOB_DB_NAME = "deun_jobs.sqlite"
LEASE_SECONDS = 600
HEARTBEAT_SECONDS = 300
DEFAULT_TIMEOUT_SECONDS = 7200
DEFAULT_MAX_ATTEMPTS = 3
MUTEX_BACKOFF_SECONDS = 60
IDLE_SLEEP_BASE = 1.0
IDLE_SLEEP_MAX = 5.0


@dataclass
class JobRecord:
    id: int
    book_name: str
    novel_path: str
    status: str
    attempts: int
    max_attempts: int
    next_run_at: float
    timeout_sec: int
    cancel_requested: int
    params: Dict[str, Any]


def _now() -> float:
    return time.time()


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_read_json(path: Path) -> Dict[str, Any]:
    if not fs.exists(path):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def map_manifest_status_to_job_status(status: str | None) -> Optional[str]:
    if not status:
        return None
    normalized = str(status).strip().lower()
    if normalized in {"success", "completed"}:
        return "succeeded"
    if normalized == "partial":
        return "partial"
    if normalized == "failed":
        return "failed"
    if normalized == "canceled":
        return "canceled"
    return None


def _map_result_status(status: str | None) -> str:
    normalized = (status or "").strip().lower()
    if normalized == "succeeded":
        return "succeeded"
    if normalized == "canceled":
        return "canceled"
    return "failed"


def _find_manifest_for_job(
    book_root: Path,
    job_id: int,
    *,
    run_id: str | None = None,
) -> Dict[str, Any]:
    if run_id:
        manifest = _safe_read_json(resolver.run_manifest_path(book_root, run_id))
        if manifest:
            return manifest
        manifest = _safe_read_json(resolver.run_job_path(book_root, run_id))
        if manifest:
            return manifest
        manifest = _safe_read_json(resolver.run_stage_manifest_path(book_root, run_id))
        if manifest:
            return manifest

    runs_path = resolver.runs_dir(book_root)
    if not fs.exists(runs_path):
        return {}
    for run_dir in runs_path.iterdir():
        if not fs.is_dir(run_dir):
            continue
        candidate = _safe_read_json(resolver.run_manifest_path(book_root, run_dir.name))
        if candidate and str(candidate.get("job_id") or "") == str(job_id):
            return candidate
        if not candidate:
            candidate = _safe_read_json(resolver.run_job_path(book_root, run_dir.name))
            if candidate and str(candidate.get("job_id") or "") == str(job_id):
                return candidate
    return {}


def _resolve_job_status(
    book_root: Path,
    job_id: int,
    *,
    run_id: str | None,
    fallback_status: str | None,
) -> str:
    manifest = _find_manifest_for_job(book_root, job_id, run_id=run_id)
    manifest_status = manifest.get("status") if manifest else None
    mapped = map_manifest_status_to_job_status(manifest_status)
    if mapped:
        return mapped
    return _map_result_status(fallback_status)


def _db_path(root: Path) -> Path:
    return root / ".jobs" / JOB_DB_NAME


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _init_db(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            book_name TEXT NOT NULL,
            novel_path TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            next_run_at REAL NOT NULL,
            lease_until REAL,
            heartbeat_at REAL,
            timeout_sec INTEGER NOT NULL DEFAULT 7200,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            runner_id TEXT,
            params_json TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status_next ON jobs(status, next_run_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_book_status ON jobs(book_name, status)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS job_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER NOT NULL,
            created_at REAL NOT NULL,
            event_type TEXT NOT NULL,
            stage_id TEXT,
            payload_json TEXT,
            FOREIGN KEY(job_id) REFERENCES jobs(id)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_job_events_job ON job_events(job_id, created_at)")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS worker_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            worker_id TEXT NOT NULL,
            created_at REAL NOT NULL,
            event_type TEXT NOT NULL,
            payload_json TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_worker_events_worker ON worker_events(worker_id, created_at)")


def _json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=True, sort_keys=True)


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        safe = text.encode("unicode_escape").decode("ascii")
        print(safe)


def _stdout_write(text: str) -> None:
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        data = text.encode(encoding, errors="replace")
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer:
            buffer.write(data)
            buffer.flush()
            return
    except Exception:
        pass
    _safe_print(text)


def _enqueue_job(
    conn: sqlite3.Connection,
    book_name: str,
    novel_path: str,
    params: Dict[str, Any],
    max_attempts: int,
    timeout_sec: int,
) -> int:
    now = _now()
    payload = _json_dumps(params)
    cur = conn.execute(
        """
        INSERT INTO jobs (book_name, novel_path, status, attempts, max_attempts,
                          created_at, updated_at, next_run_at, timeout_sec, params_json)
        VALUES (?, ?, 'queued', 0, ?, ?, ?, ?, ?, ?)
        """,
        (book_name, novel_path, max_attempts, now, now, now, timeout_sec, payload),
    )
    return int(cur.lastrowid)


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=int(row["id"]),
        book_name=row["book_name"],
        novel_path=row["novel_path"],
        status=row["status"],
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        next_run_at=float(row["next_run_at"]),
        timeout_sec=int(row["timeout_sec"]),
        cancel_requested=int(row["cancel_requested"]),
        params=json.loads(row["params_json"]),
    )


def _get_job(conn: sqlite3.Connection, job_id: int) -> Optional[JobRecord]:
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not row:
        return None
    return _row_to_job(row)


def _record_event(conn: sqlite3.Connection, job_id: int, event: Dict[str, Any]) -> None:
    event_type = event.get("event_type", "event")
    stage_id = event.get("stage_id")
    payload = dict(event)
    payload.pop("event_type", None)
    payload.pop("stage_id", None)
    conn.execute(
        """
        INSERT INTO job_events (job_id, created_at, event_type, stage_id, payload_json)
        VALUES (?, ?, ?, ?, ?)
        """,
        (job_id, _now(), event_type, stage_id, _json_dumps(payload)),
    )


def _record_worker_event(conn: sqlite3.Connection, worker_id: str, event: Dict[str, Any]) -> None:
    event_type = event.get("event_type", "worker_event")
    payload = dict(event)
    payload.pop("event_type", None)
    conn.execute(
        """
        INSERT INTO worker_events (worker_id, created_at, event_type, payload_json)
        VALUES (?, ?, ?, ?)
        """,
        (worker_id, _now(), event_type, _json_dumps(payload)),
    )


def _requeue_expired_leases(conn: sqlite3.Connection) -> List[int]:
    now = _now()
    rows = conn.execute(
        """
        SELECT id FROM jobs
        WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?
        """,
        (now,),
    ).fetchall()
    job_ids = [int(r["id"]) for r in rows]
    if job_ids:
        conn.execute(
            """
            UPDATE jobs
            SET status='queued', runner_id=NULL, lease_until=NULL, updated_at=?, next_run_at=?
            WHERE status='running' AND lease_until IS NOT NULL AND lease_until < ?
            """,
            (now, now, now),
        )
    return job_ids


def _cancel_queued_jobs(conn: sqlite3.Connection) -> List[int]:
    now = _now()
    rows = conn.execute(
        """
        SELECT id FROM jobs
        WHERE cancel_requested=1 AND status IN ('queued', 'retry')
        """
    ).fetchall()
    job_ids = [int(r["id"]) for r in rows]
    if job_ids:
        conn.execute(
            """
            UPDATE jobs
            SET status='canceled', updated_at=?
            WHERE cancel_requested=1 AND status IN ('queued', 'retry')
            """,
            (now,),
        )
    return job_ids


def _claim_next_job(conn: sqlite3.Connection, worker_id: str) -> Optional[JobRecord]:
    now = _now()
    for _ in range(5):
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM jobs
            WHERE status IN ('queued', 'retry') AND next_run_at <= ?
            ORDER BY next_run_at ASC, id ASC
            LIMIT 1
            """,
            (now,),
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            return None
        book_name = row["book_name"]
        job_id = int(row["id"])
        lock = conn.execute(
            """
            SELECT 1 FROM jobs
            WHERE book_name=? AND status='running' AND lease_until IS NOT NULL AND lease_until > ? AND id <> ?
            """,
            (book_name, now, job_id),
        ).fetchone()
        if lock:
            bump = now + MUTEX_BACKOFF_SECONDS
            conn.execute(
                "UPDATE jobs SET next_run_at=?, updated_at=? WHERE id=?",
                (bump, now, job_id),
            )
            _record_event(
                conn,
                job_id,
                {
                    "event_type": "job_mutex_blocked",
                    "timestamp": _iso_now(),
                    "book_name": book_name,
                    "bumped_next_run_at": int(bump),
                },
            )
            conn.execute("COMMIT")
            continue
        lease_until = now + LEASE_SECONDS
        cur = conn.execute(
            """
            UPDATE jobs
            SET status='running', runner_id=?, lease_until=?, heartbeat_at=?, updated_at=?
            WHERE id=? AND status IN ('queued', 'retry')
            """,
            (worker_id, lease_until, now, now, job_id),
        )
        conn.execute("COMMIT")
        if cur.rowcount == 1:
            _record_event(conn, job_id, {"event_type": "job_claimed", "timestamp": _iso_now()})
            return _get_job(conn, job_id)
    return None


def _heartbeat(conn: sqlite3.Connection, job_id: int, worker_id: str) -> None:
    now = _now()
    conn.execute(
        """
        UPDATE jobs
        SET heartbeat_at=?, lease_until=?, updated_at=?
        WHERE id=? AND status='running' AND runner_id=?
        """,
        (now, now + LEASE_SECONDS, now, job_id, worker_id),
    )


def _backoff_seconds(attempts: int) -> float:
    base = 60.0
    return min(base * (2 ** max(attempts - 1, 0)), 1800.0)


def _job_log_path(root: Path, book_name: str, job_id: int) -> Path:
    logs_dir = root / "output" / book_name / ".work" / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir / f"job_{job_id}.log"


def _child_run(
    job_id: int,
    params: Dict[str, Any],
    event_queue: mp.Queue,
    result_queue: mp.Queue,
    cancel_event: mp.Event,
    log_path: str,
) -> None:
    log_file = open(log_path, "a", encoding="utf-8")
    sys.stdout = log_file
    sys.stderr = log_file

    def emit(event: Dict[str, Any]) -> None:
        payload = dict(event)
        payload.setdefault("timestamp", _iso_now())
        payload["job_id"] = job_id
        event_queue.put(payload)

    def should_cancel() -> bool:
        return cancel_event.is_set()

    emit({"event_type": "job_start"})
    try:
        emit({"event_type": "pipeline_start"})
        run_pipeline(
            book_name=params.get("book_name", ""),
            novel_path=params.get("novel_path"),
            limit_chapters=params.get("limit_chapters"),
            limit_sentences=params.get("limit_sentences"),
            stages=params.get("stages"),
            from_stage=params.get("from_stage"),
            to_stage=params.get("to_stage"),
            resume=params.get("resume", False),
            no_cache=params.get("no_cache", False),
            force_stages=params.get("force_stages"),
            invalidate_stages=params.get("invalidate_stages"),
            flags=params.get("flags"),
            run_id_override=params.get("run_id"),
            job_id=job_id,
            event_callback=emit,
            cancel_callback=should_cancel,
        )
        emit({"event_type": "pipeline_exit", "status": "succeeded", "return_code": 0})
        emit({"event_type": "job_succeeded"})
        result_queue.put({"status": "succeeded"})
    except PipelineCanceled as exc:
        emit({"event_type": "pipeline_exit", "status": "canceled", "return_code": 130, "error": str(exc)})
        emit({"event_type": "job_canceled"})
        result_queue.put({"status": "canceled", "error": str(exc)})
    except Exception as exc:  # noqa: BLE001
        err = "".join(traceback.format_exception(exc)).strip()
        emit({"event_type": "pipeline_exit", "status": "error", "return_code": 1, "error": str(exc)})
        emit({"event_type": "pipeline_error", "error": str(exc)})
        result_queue.put({"status": "error", "error": str(exc), "traceback": err})
    finally:
        log_file.flush()
        log_file.close()


class EventWriter(threading.Thread):
    def __init__(self, db_path: Path, job_id: int, event_queue: mp.Queue, stop_event: threading.Event) -> None:
        super().__init__(daemon=True)
        self.db_path = db_path
        self.job_id = job_id
        self.event_queue = event_queue
        self.stop_event = stop_event

    def run(self) -> None:
        conn = _connect(self.db_path)
        _init_db(conn)
        idle_ticks = 0
        while True:
            try:
                event = self.event_queue.get(timeout=0.5)
            except queue.Empty:
                if self.stop_event.is_set():
                    idle_ticks += 1
                    if idle_ticks >= 4:
                        break
                continue
            idle_ticks = 0
            try:
                _record_event(conn, self.job_id, event)
            except Exception:
                pass
        conn.close()


def _run_job(db_path: Path, job: JobRecord, worker_id: str) -> None:
    event_queue: mp.Queue = mp.Queue()
    result_queue: mp.Queue = mp.Queue()
    cancel_event = mp.Event()
    log_path = _job_log_path(db_path.parents[1], job.book_name, job.id)

    stop_event = threading.Event()
    writer = EventWriter(db_path, job.id, event_queue, stop_event)
    writer.start()

    proc = mp.get_context("spawn").Process(
        target=_child_run,
        args=(job.id, job.params, event_queue, result_queue, cancel_event, str(log_path)),
        daemon=True,
    )
    proc.start()

    conn = _connect(db_path)
    _init_db(conn)
    start_time = _now()
    last_heartbeat = start_time

    try:
        while proc.is_alive():
            now = _now()
            if now - last_heartbeat >= HEARTBEAT_SECONDS:
                _heartbeat(conn, job.id, worker_id)
                _record_event(conn, job.id, {"event_type": "heartbeat"})
                last_heartbeat = now

            row = conn.execute(
                "SELECT cancel_requested FROM jobs WHERE id=? AND status='running'", (job.id,)
            ).fetchone()
            if row and int(row["cancel_requested"]) == 1:
                cancel_event.set()

            if now - start_time >= job.timeout_sec:
                _record_event(
                    conn,
                    job.id,
                    {
                        "event_type": "job_timeout",
                        "timestamp": _iso_now(),
                        "timeout_sec": job.timeout_sec,
                        "elapsed_sec": int(now - start_time),
                    },
                )
                _record_event(conn, job.id, {"event_type": "job_kill_requested", "timestamp": _iso_now()})
                proc.terminate()
                proc.join(timeout=5)
                _record_event(conn, job.id, {"event_type": "job_killed", "timestamp": _iso_now()})
                break

            time.sleep(1.0)

        proc.join(timeout=5)
    finally:
        stop_event.set()
        writer.join(timeout=5)

    result: Dict[str, Any] = {"status": "error", "error": "missing_result"}
    try:
        result = result_queue.get_nowait()
    except Exception:
        pass

    status = result.get("status", "error")
    now = _now()
    root = db_path.parents[1]
    book_root = resolver.book_dir(root / "output", job.book_name)
    run_id = job.params.get("run_id") if isinstance(job.params, dict) else None
    final_status = _resolve_job_status(
        book_root,
        job.id,
        run_id=run_id,
        fallback_status=status,
    )

    if final_status in {"succeeded", "partial"}:
        conn.execute(
            """
            UPDATE jobs
            SET status=?, updated_at=?, lease_until=NULL, runner_id=NULL
            WHERE id=?
            """,
            (final_status, now, job.id),
        )
    elif final_status == "canceled":
        conn.execute(
            """
            UPDATE jobs
            SET status='canceled', updated_at=?, lease_until=NULL, runner_id=NULL
            WHERE id=?
            """,
            (now, job.id),
        )
    else:
        attempts = job.attempts + 1
        if attempts >= job.max_attempts:
            conn.execute(
                """
                UPDATE jobs
                SET status='failed', attempts=?, last_error=?, updated_at=?, lease_until=NULL, runner_id=NULL
                WHERE id=?
                """,
                (attempts, result.get("error"), now, job.id),
            )
            _record_event(conn, job.id, {"event_type": "job_failed", "timestamp": _iso_now()})
        else:
            next_run = now + _backoff_seconds(attempts)
            conn.execute(
                """
                UPDATE jobs
                SET status='retry', attempts=?, last_error=?, updated_at=?, next_run_at=?, lease_until=NULL, runner_id=NULL
                WHERE id=?
                """,
                (attempts, result.get("error"), now, next_run, job.id),
            )
            _record_event(
                conn,
                job.id,
                {
                    "event_type": "job_retry_scheduled",
                    "timestamp": _iso_now(),
                    "attempts": attempts,
                    "next_run_at": int(next_run),
                    "delay_sec": int(round(next_run - now)),
                },
            )
    conn.close()


def _tail_events(conn: sqlite3.Connection, job_id: int, follow: bool, limit: Optional[int]) -> None:
    last_id = 0
    if limit:
        rows = conn.execute(
            """
            SELECT id, created_at, event_type, stage_id, payload_json
            FROM job_events
            WHERE job_id=?
            ORDER BY id DESC
            LIMIT ?
            """,
            (job_id, limit),
        ).fetchall()
        for row in reversed(rows):
            payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
            payload["event_type"] = row["event_type"]
            if row["stage_id"]:
                payload["stage_id"] = row["stage_id"]
            payload["ts"] = row["created_at"]
            print(_json_dumps(payload))
            last_id = int(row["id"])
        if not follow:
            return
    while True:
        rows = conn.execute(
            "SELECT id, created_at, event_type, stage_id, payload_json FROM job_events WHERE job_id=? AND id>? ORDER BY id",
            (job_id, last_id),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
            payload["event_type"] = row["event_type"]
            if row["stage_id"]:
                payload["stage_id"] = row["stage_id"]
            payload["ts"] = row["created_at"]
            print(_json_dumps(payload))
            last_id = int(row["id"])
        if not follow:
            break
        time.sleep(1.0)


def _tail_log(root: Path, book_name: str, job_id: int, follow: bool, limit: Optional[int]) -> None:
    log_path = _job_log_path(root, book_name, job_id)
    if not fs.exists(log_path):
        _safe_print(f"log not found: {log_path}")
        return
    with log_path.open("r", encoding="utf-8", errors="replace") as handle:
        if not follow:
            if limit:
                lines = handle.read().splitlines()[-limit:]
                for line in lines:
                    _stdout_write(f"{line}\n")
            else:
                _stdout_write(handle.read())
            return
        if limit:
            lines = handle.read().splitlines()[-limit:]
            for line in lines:
                _stdout_write(f"{line}\n")
        handle.seek(0, os.SEEK_END)
        while True:
            line = handle.readline()
            if line:
                _stdout_write(line)
            else:
                time.sleep(0.5)


def _tail_worker_events(conn: sqlite3.Connection, worker_id: str, follow: bool, limit: Optional[int]) -> None:
    last_id = 0
    if limit:
        rows = conn.execute(
            """
            SELECT id, created_at, event_type, payload_json
            FROM worker_events
            WHERE worker_id=?
            ORDER BY id DESC
            LIMIT ?
            """,
            (worker_id, limit),
        ).fetchall()
        for row in reversed(rows):
            payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
            payload["event_type"] = row["event_type"]
            payload["ts"] = row["created_at"]
            print(_json_dumps(payload))
            last_id = int(row["id"])
        if not follow:
            return
    while True:
        rows = conn.execute(
            "SELECT id, created_at, event_type, payload_json FROM worker_events WHERE worker_id=? AND id>? ORDER BY id",
            (worker_id, last_id),
        ).fetchall()
        for row in rows:
            payload = json.loads(row["payload_json"]) if row["payload_json"] else {}
            payload["event_type"] = row["event_type"]
            payload["ts"] = row["created_at"]
            print(_json_dumps(payload))
            last_id = int(row["id"])
        if not follow:
            break
        time.sleep(1.0)


def _parse_params(args: argparse.Namespace) -> Dict[str, Any]:
    flags = {key: getattr(args, key) for key in SKIP_FLAG_MAP.keys()}
    flags.update(
        {
            "validate_strict": args.validate_strict,
            "prompt_version": args.prompt_version,
            "low_confidence_threshold": args.low_confidence_threshold,
        }
    )
    return {
        "book_name": args.book_name,
        "novel_path": args.novel_path,
        "run_id": sanitize_run_id(args.run_id) if args.run_id else None,
        "limit_chapters": args.limit_chapters,
        "limit_sentences": args.limit_sentences,
        "stages": args.stages.split(",") if args.stages else None,
        "from_stage": args.from_stage,
        "to_stage": args.to_stage,
        "resume": args.resume,
        "no_cache": args.no_cache,
        "force_stages": args.force_stage.split(",") if args.force_stage else None,
        "invalidate_stages": args.invalidate.split(",") if args.invalidate else None,
        "flags": flags,
    }


def _format_ts(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def _list_jobs(conn: sqlite3.Connection, limit: int) -> None:
    rows = conn.execute(
        "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?",
        (limit,),
    ).fetchall()
    for row in rows:
        data = dict(row)
        data["next_run_at"] = _format_ts(data.get("next_run_at"))
        data["lease_until"] = _format_ts(data.get("lease_until"))
        data["updated_at"] = _format_ts(data.get("updated_at"))
        print(_json_dumps({k: data.get(k) for k in [
            "id",
            "status",
            "book_name",
            "attempts",
            "max_attempts",
            "next_run_at",
            "lease_until",
            "runner_id",
            "updated_at",
        ]}))


def _worker_loop(db_path: Path, worker_id: str, once: bool) -> None:
    conn = _connect(db_path)
    _init_db(conn)
    idle_sleep = IDLE_SLEEP_BASE
    last_idle_sleep: Optional[float] = None
    while True:
        requeued = _requeue_expired_leases(conn)
        for job_id in requeued:
            _record_event(conn, job_id, {"event_type": "lease_expired", "timestamp": _iso_now()})
        canceled = _cancel_queued_jobs(conn)
        for job_id in canceled:
            _record_event(conn, job_id, {"event_type": "job_canceled", "timestamp": _iso_now()})

        job = _claim_next_job(conn, worker_id)
        if not job:
            if last_idle_sleep != idle_sleep:
                _record_worker_event(
                    conn,
                    worker_id,
                    {
                        "event_type": "worker_idle",
                        "timestamp": _iso_now(),
                        "sleep_seconds": idle_sleep,
                    },
                )
                last_idle_sleep = idle_sleep
            time.sleep(idle_sleep)
            idle_sleep = min(idle_sleep * 2, IDLE_SLEEP_MAX)
            if once:
                break
            continue
        idle_sleep = IDLE_SLEEP_BASE
        last_idle_sleep = None
        _record_event(conn, job.id, {"event_type": "job_running", "timestamp": _iso_now()})
        _run_job(db_path, job, worker_id)
    conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="DEUN job runner")
    sub = parser.add_subparsers(dest="cmd", required=True)

    enqueue = sub.add_parser("enqueue", help="Enqueue a pipeline job")
    enqueue.add_argument("--book-name", required=True)
    enqueue.add_argument("--novel-path", required=True)
    enqueue.add_argument("--limit-chapters", type=int, default=None)
    enqueue.add_argument("--limit-sentences", type=int, default=None)
    enqueue.add_argument("--run-id", type=str, default=None)
    enqueue.add_argument("--stages", type=str, default=None)
    enqueue.add_argument("--from-stage", type=str, default=None)
    enqueue.add_argument("--to-stage", type=str, default=None)
    enqueue.add_argument("--resume", action="store_true")
    enqueue.add_argument("--no-cache", action="store_true")
    enqueue.add_argument("--force-stage", type=str, default=None)
    enqueue.add_argument("--invalidate", type=str, default=None)
    enqueue.add_argument("--max-attempts", type=int, default=DEFAULT_MAX_ATTEMPTS)
    enqueue.add_argument("--timeout-sec", type=int, default=DEFAULT_TIMEOUT_SECONDS)
    enqueue.add_argument("--prompt-version", type=str, default=None)
    enqueue.add_argument("--low-confidence-threshold", type=float, default=0.5)
    for key, flag in SKIP_FLAG_MAP.items():
        enqueue.add_argument(flag, action="store_true", dest=key)
    enqueue.add_argument("--validate-strict", action="store_true")

    worker = sub.add_parser("worker", help="Run a worker loop")
    worker.add_argument("--worker-id", type=str, default=None)
    worker.add_argument("--once", action="store_true", help="Exit after one job if idle")
    worker.add_argument("--max-workers", type=int, default=1)

    init_db = sub.add_parser("init-db", help="Initialize the job database")

    show = sub.add_parser("show", help="Show job record")
    show.add_argument("job_id", type=int)

    list_jobs = sub.add_parser("list", help="List jobs")
    list_jobs.add_argument("--limit", type=int, default=50)

    cancel = sub.add_parser("cancel", help="Cancel a job")
    cancel.add_argument("job_id", type=int)

    tail = sub.add_parser("tail-events", help="Tail job events")
    tail.add_argument("job_id", type=int)
    tail.add_argument("--follow", action="store_true")
    tail.add_argument("--n", type=int, default=None)

    tail_log = sub.add_parser("tail-log", help="Tail job log")
    tail_log.add_argument("job_id", type=int)
    tail_log.add_argument("--book-name", required=True)
    tail_log.add_argument("--follow", action="store_true")
    tail_log.add_argument("--n", type=int, default=None)

    tail_worker = sub.add_parser("tail-worker", help="Tail worker events")
    tail_worker.add_argument("--worker-id", required=True)
    tail_worker.add_argument("--follow", action="store_true")
    tail_worker.add_argument("--n", type=int, default=None)

    args = parser.parse_args()

    root = Path(__file__).resolve().parents[1]
    db_path = _db_path(root)
    conn = _connect(db_path)
    _init_db(conn)

    if args.cmd == "init-db":
        print(str(db_path))
        return

    if args.cmd == "enqueue":
        params = _parse_params(args)
        job_id = _enqueue_job(
            conn,
            args.book_name,
            args.novel_path,
            params,
            args.max_attempts,
            args.timeout_sec,
        )
        _record_event(conn, job_id, {"event_type": "job_enqueued", "timestamp": _iso_now()})
        print(job_id)
        return

    if args.cmd == "worker":
        max_workers = max(1, args.max_workers)
        if max_workers == 1:
            worker_id = args.worker_id or f"worker-{os.getpid()}"
            _worker_loop(db_path, worker_id, args.once)
            return
        procs = []
        for idx in range(max_workers):
            worker_id = f"worker-{os.getpid()}-{idx}"
            proc = mp.get_context("spawn").Process(
                target=_worker_loop,
                args=(db_path, worker_id, args.once),
                daemon=False,
            )
            proc.start()
            procs.append(proc)
        for proc in procs:
            proc.join()
        return

    if args.cmd == "show":
        job = _get_job(conn, args.job_id)
        if not job:
            print("job not found")
            return
        data = job.__dict__
        data["next_run_at"] = _format_ts(job.next_run_at)
        print(_json_dumps(data))
        return

    if args.cmd == "list":
        _list_jobs(conn, args.limit)
        return

    if args.cmd == "cancel":
        now = _now()
        conn.execute(
            "UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=?", (now, args.job_id)
        )
        job = _get_job(conn, args.job_id)
        if job and job.status in {"queued", "retry"}:
            conn.execute(
                "UPDATE jobs SET status='canceled', updated_at=? WHERE id=?", (now, args.job_id)
            )
            _record_event(conn, args.job_id, {"event_type": "job_canceled", "timestamp": _iso_now()})
        else:
            _record_event(conn, args.job_id, {"event_type": "job_cancel_requested", "timestamp": _iso_now()})
        return

    if args.cmd == "tail-events":
        _tail_events(conn, args.job_id, args.follow, args.n)
        return

    if args.cmd == "tail-log":
        _tail_log(root, args.book_name, args.job_id, args.follow, args.n)
        return

    if args.cmd == "tail-worker":
        _tail_worker_events(conn, args.worker_id, args.follow, args.n)
        return


if __name__ == "__main__":
    main()
