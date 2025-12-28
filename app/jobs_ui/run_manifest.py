from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.utils import fs, resolver
from app.utils.data_loaders import sanitize_book_name


def _safe_read(path: Path) -> Dict[str, Any]:
    if not fs.exists(path):
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _parse_iso(ts: Any) -> Optional[float]:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _iter_run_manifest_paths(output_root: Path) -> List[Path]:
    manifest_paths: List[Path] = []
    if not fs.exists(output_root):
        return manifest_paths
    for book_dir in sorted(output_root.iterdir()):
        if not fs.is_dir(book_dir):
            continue
        book_root = resolver.resolve_book_dir(book_dir)
        runs_path = resolver.runs_dir(book_root)
        if not fs.exists(runs_path):
            continue
        for run_dir in sorted(runs_path.iterdir()):
            if not fs.is_dir(run_dir):
                continue
            manifest_path = resolver.run_manifest_path(book_root, run_dir.name)
            if fs.exists(manifest_path):
                manifest_paths.append(manifest_path)
    return manifest_paths


def list_job_manifests(
    output_root: Path,
    *,
    status: List[str] | None = None,
    book_query: str | None = None,
    limit: int = 200,
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    status_filter = [s for s in (status or []) if s]
    if "completed" in status_filter and "success" not in status_filter:
        status_filter.append("success")
    if "success" in status_filter and "completed" not in status_filter:
        status_filter.append("completed")
    book_query = (book_query or "").strip().lower()

    for manifest_path in _iter_run_manifest_paths(output_root):
        job = _safe_read(manifest_path)
        if not job:
            continue
        book_dir = manifest_path.parents[2] if len(manifest_path.parents) > 2 else manifest_path.parents[1]
        book_name = job.get("book") or book_dir.name
        job["book"] = book_name
        job["run_id"] = job.get("run_id") or manifest_path.parent.name
        job["_path"] = str(manifest_path)
        job["_book_dir"] = book_dir.name
        started_at = job.get("start_time") or job.get("started_at")
        ended_at = job.get("end_time") or job.get("ended_at")
        job["_started_at_ts"] = _parse_iso(started_at) or _parse_iso(ended_at) or 0

        if status_filter and job.get("status") not in status_filter:
            continue
        if book_query and book_query not in str(book_name).lower():
            continue
        results.append(job)

    results.sort(key=lambda item: item.get("_started_at_ts", 0), reverse=True)
    if limit > 0:
        results = results[:limit]
    return results


def get_job_manifest(output_root: Path, book_name: str, run_id: str) -> Dict[str, Any]:
    safe_book = sanitize_book_name(book_name)
    book_root = resolver.book_dir(Path(output_root), safe_book)
    manifest_path = resolver.run_manifest_path(book_root, run_id)
    job = _safe_read(manifest_path)
    if job:
        job["book"] = job.get("book") or book_name
        job["run_id"] = job.get("run_id") or run_id
        job["_path"] = str(manifest_path)
    return job
