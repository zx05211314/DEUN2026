from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Optional

from app.utils.output_contract import ALL_ARTIFACTS
from app.utils.status import is_success_like


RUNS_DIRNAME = "_runs"
ARTIFACTS_DIRNAME = "artifacts"
INPUTS_DIRNAME = "inputs"
REPORTS_DIRNAME = "reports"
LOCK_FILENAME = ".lock"
LATEST_RUN_FILENAME = "latest_run_id.txt"

_LEGACY_ARTIFACTS = [
    "items.json",
    "relations.json",
    "semantic_relations.json",
    "timeline.json",
]

_FILE_LIKE_NAMES = set(ALL_ARTIFACTS.values()) | {
    "manifest.json",
    "run_manifest.json",
    "job.json",
    "metadata_summary.json",
}


RunStatus = Literal["running", "completed", "partial", "failed", "canceled", "unknown"]
ResolveMode = Literal["runs", "legacy", "missing"]
FallbackReason = Literal[
    "using_default",
    "default_missing",
    "default_no_job",
    "default_not_completed",
    "fallback_latest_completed",
    "fallback_latest_any",
    "legacy_mode",
    "missing_all",
    "explicit",
    "explicit_missing",
    "manifest_bad",
    "latest_file",
    "latest_manifest",
]


@dataclass(frozen=True)
class SelectedRun:
    run_id: str
    run_dir: Path
    status: RunStatus = "unknown"
    pipeline_version: str | None = None
    started_at: str | None = None
    ended_at: str | None = None


@dataclass(frozen=True)
class ResolveResult:
    mode: ResolveMode
    selected: SelectedRun | None
    reason: FallbackReason
    warnings: List[str]

    @property
    def run_id(self) -> Optional[str]:
        return self.selected.run_id if self.selected else None

    @property
    def manifest_path(self) -> Optional[Path]:
        if self.selected and self.mode == "runs":
            return self.selected.run_dir / "run_manifest.json"
        return None


def _sanitize_book_name(book: str) -> str:
    return re.sub(r"[\\/:*?\"<>|]+", "", book or "").strip()


def _safe_read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _read_json_with_error(path: Path) -> tuple[Any, Optional[str]]:
    if not path.exists():
        return {}, "missing"
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except Exception as exc:
        return {}, f"invalid_json: {exc}"


def _manifest_error(path: Path) -> Optional[str]:
    if not path.exists():
        return None
    _, error = _read_json_with_error(path)
    return error if error and error != "missing" else None


def _atomic_write_json(path: Path, data: Any, *, fsync: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2))
        handle.flush()
        if fsync:
            os.fsync(handle.fileno())
    tmp_path.replace(path)


def _atomic_write_text(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(data, encoding="utf-8")
    tmp_path.replace(path)


def _parse_iso(ts: Any) -> Optional[float]:
    if not ts:
        return None
    try:
        value = str(ts).strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return None


def _coerce_status(value: Any) -> RunStatus:
    if value in {"running", "completed", "partial", "failed", "canceled"}:
        return value
    if value == "success":
        return "completed"
    return "unknown"


def _run_sort_ts(run_path: Path, job: Optional[Dict[str, Any]]) -> float:
    manifest_ts: List[float] = []
    for name in ("run_manifest.json", "manifest.json", "job.json"):
        candidate = run_path / name
        if candidate.exists():
            try:
                manifest_ts.append(candidate.stat().st_mtime)
            except Exception:
                pass
    if manifest_ts:
        return max(manifest_ts)

    ts = None
    if job:
        ts = (
            _parse_iso(job.get("started_at"))
            or _parse_iso(job.get("ended_at"))
            or _parse_iso(job.get("start_time"))
            or _parse_iso(job.get("end_time"))
        )
    if ts is not None:
        return ts
    try:
        return run_path.stat().st_mtime
    except Exception:
        return 0.0


def _build_selected_run(run_id: str, run_path: Path, job: Optional[Dict[str, Any]]) -> SelectedRun:
    job = job if isinstance(job, dict) else {}
    status = _coerce_status(job.get("status"))
    started_at = job.get("started_at") or job.get("start_time")
    ended_at = job.get("ended_at") or job.get("end_time")
    return SelectedRun(
        run_id=str(job.get("run_id") or run_id),
        run_dir=run_path,
        status=status,
        pipeline_version=job.get("pipeline_version"),
        started_at=started_at,
        ended_at=ended_at,
    )


def _normalize_artifact_key(name: str) -> str:
    if not name:
        return ""
    cleaned = name.strip()
    if cleaned.endswith(".json"):
        stem = cleaned[:-5]
        if stem in ALL_ARTIFACTS:
            return stem
    return cleaned


def _artifact_filename(logical_or_filename: str) -> str:
    key = _normalize_artifact_key(logical_or_filename)
    if key in ALL_ARTIFACTS:
        return ALL_ARTIFACTS[key]
    if logical_or_filename.endswith(".json"):
        return logical_or_filename
    raise KeyError(f"Unknown artifact key: {logical_or_filename}")


def _resolve_relpath(base: Path, value: str) -> Path:
    candidate = Path(str(value))
    if candidate.is_absolute() or candidate.drive:
        return candidate
    return base / candidate


def _normalize_candidate(path: Path) -> Path:
    candidate = Path(path)
    if candidate.name in _FILE_LIKE_NAMES:
        return candidate.parent
    if candidate.suffix and candidate.parent.name in {ARTIFACTS_DIRNAME, INPUTS_DIRNAME, REPORTS_DIRNAME}:
        return candidate.parent
    return candidate


def resolve_artifact_from_job(
    book_dir_path: Path,
    run_id: str,
    job: Dict[str, Any],
    name: str,
) -> Optional[Path]:
    if not isinstance(job, dict):
        return None
    artifacts = job.get("artifacts")
    if not isinstance(artifacts, list):
        return None

    logical = _normalize_artifact_key(name)
    filename = name if name.endswith(".json") else ALL_ARTIFACTS.get(logical)
    if not filename and "." in name:
        filename = name

    def _entry_matches(entry: Dict[str, Any]) -> bool:
        if logical and entry.get("name") == logical:
            return True
        if filename and entry.get("filename") == filename:
            return True
        if filename:
            for key in ("book_relpath", "run_relpath", "path"):
                value = entry.get(key)
                if isinstance(value, str) and value.replace("\\", "/").endswith(filename):
                    return True
        return False

    for entry in artifacts:
        if not isinstance(entry, dict):
            continue
        if not _entry_matches(entry):
            continue
        book_relpath = entry.get("book_relpath")
        if isinstance(book_relpath, str) and book_relpath:
            return book_dir_path / book_relpath
        run_relpath = entry.get("run_relpath")
        if isinstance(run_relpath, str) and run_relpath:
            return run_dir(book_dir_path, run_id) / run_relpath
        legacy = entry.get("path")
        if isinstance(legacy, str) and legacy:
            candidate = _resolve_relpath(run_dir(book_dir_path, run_id), legacy)
            if candidate.exists():
                return candidate
            fallback = _resolve_relpath(book_dir_path, legacy)
            if fallback.exists():
                return fallback
            return candidate
        if filename:
            return run_artifacts_dir(book_dir_path, run_id) / filename
    return None


def resolve_book_dir(path: Path) -> Path:
    candidate = _normalize_candidate(path)
    if candidate.name == ARTIFACTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parents[2]
    if candidate.name == INPUTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parents[2]
    if candidate.name == REPORTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parents[2]
    if candidate.parent.name == RUNS_DIRNAME:
        return candidate.parent.parent
    return candidate


def resolve_run_id(path: Path) -> Optional[str]:
    candidate = _normalize_candidate(path)
    if candidate.name == ARTIFACTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parent.name
    if candidate.name == INPUTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parent.name
    if candidate.name == REPORTS_DIRNAME and candidate.parent.parent.name == RUNS_DIRNAME:
        return candidate.parent.name
    if candidate.parent.name == RUNS_DIRNAME:
        return candidate.name
    return None


def book_dir(output_root: Path, book: str) -> Path:
    return Path(output_root) / _sanitize_book_name(book)


def runs_dir(book_dir_path: Path) -> Path:
    return book_dir_path / RUNS_DIRNAME


def run_dir(book_dir_path: Path, run_id: str) -> Path:
    return runs_dir(book_dir_path) / run_id


def latest_run_id_path(book_dir_path: Path) -> Path:
    return runs_dir(book_dir_path) / LATEST_RUN_FILENAME


def run_artifacts_dir(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / ARTIFACTS_DIRNAME


def run_inputs_dir(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / INPUTS_DIRNAME


def run_reports_dir(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / REPORTS_DIRNAME


def comparisons_dir(book_dir_path: Path) -> Path:
    return book_dir_path / "_comparisons"


def quality_dir(book_dir_path: Path) -> Path:
    return book_dir_path / "_quality"


def metadata_path(book_dir_path: Path) -> Path:
    return book_dir_path / "metadata_summary.json"


def metadata_summary_path(book_dir_path: Path) -> Path:
    return book_dir_path / "metadata_summary.json"


def run_metadata_path(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / "metadata.json"


def run_job_path(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / "job.json"


def run_stage_manifest_path(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / "manifest.json"


def run_manifest_path(book_dir_path: Path, run_id: str) -> Path:
    return run_dir(book_dir_path, run_id) / "run_manifest.json"


def run_quality_path(book_dir_path: Path, run_id: str) -> Path:
    return run_reports_dir(book_dir_path, run_id) / "quality.json"


def _default_run_from_manifests(book_dir_path: Path) -> Optional[str]:
    runs_path = runs_dir(book_dir_path)
    if not runs_path.exists():
        return None
    candidates: List[tuple[float, str]] = []
    for run_path in runs_path.iterdir():
        if not run_path.is_dir():
            continue
        manifest_path = run_manifest_path(book_dir_path, run_path.name)
        if not manifest_path.exists():
            continue
        data = _safe_read_json(manifest_path, {})
        if not isinstance(data, dict):
            continue
        selected_at = data.get("default_selected_at")
        if not selected_at:
            continue
        if not is_success_like(data):
            continue
        ts = (
            _parse_iso(selected_at)
            or _parse_iso(data.get("end_time") or data.get("ended_at"))
            or _parse_iso(data.get("start_time") or data.get("started_at"))
        )
        if ts is None:
            try:
                ts = run_path.stat().st_mtime
            except Exception:
                ts = 0.0
        run_id = str(data.get("run_id") or run_path.name)
        candidates.append((ts, run_id))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def get_default_run_id(book_dir_path: Path) -> Optional[str]:
    run_id = _default_run_from_manifests(book_dir_path)
    if run_id:
        return run_id
    data = _safe_read_json(metadata_summary_path(book_dir_path), {})
    run_id = None
    if isinstance(data, dict):
        run_id = data.get("default_run_id") or data.get("latest_run_id")
    return str(run_id) if run_id else None


def get_manifest_default_run_id(book_dir_path: Path) -> Optional[str]:
    return _default_run_from_manifests(book_dir_path)


def get_latest_run_id(book_dir_path: Path) -> Optional[str]:
    path = latest_run_id_path(book_dir_path)
    if not path.exists():
        return None
    try:
        value = path.read_text(encoding="utf-8").strip()
    except Exception:
        return None
    return value or None


def set_latest_run_id(book_dir_path: Path, run_id: str) -> None:
    if not run_id:
        return
    _atomic_write_text(latest_run_id_path(book_dir_path), str(run_id).strip())


def list_runs(book_dir_path: Path) -> List[SelectedRun]:
    results: List[SelectedRun] = []
    runs_path = runs_dir(book_dir_path)
    if not runs_path.exists():
        return results
    entries: List[tuple[float, SelectedRun]] = []
    for run_path in runs_path.iterdir():
        if not run_path.is_dir():
            continue
        manifest_path = run_path / "run_manifest.json"
        job_path = run_path / "job.json"
        data = None
        if manifest_path.exists():
            data = _safe_read_json(manifest_path, {})
        elif job_path.exists():
            data = _safe_read_json(job_path, {})
        job_data = data if isinstance(data, dict) else None
        run_id = str(job_data.get("run_id") or run_path.name) if job_data else run_path.name
        selected = _build_selected_run(run_id, run_path, job_data)
        entries.append((_run_sort_ts(run_path, job_data), selected))
    entries.sort(key=lambda item: item[0], reverse=True)
    results = [entry[1] for entry in entries]
    return results


def detect_legacy(book_dir_path: Path) -> bool:
    for name in _LEGACY_ARTIFACTS:
        if (book_dir_path / name).exists():
            return True
    return False


def choose_run(
    book_dir_path: Path,
    prefer: str = "default",
    allow_failed_default: bool = True,
) -> ResolveResult:
    warnings: List[str] = []
    if prefer == "default":
        default_id = get_default_run_id(book_dir_path)
        if default_id:
            manifest_path = run_manifest_path(book_dir_path, default_id)
            if not manifest_path.exists():
                warnings.append("default_manifest_missing")
                default_id = None
        if default_id:
            resolved_default = resolve_explicit_run(book_dir_path, default_id)
            warnings.extend(resolved_default.warnings)
            if resolved_default.reason == "manifest_bad" and resolved_default.selected:
                return ResolveResult(
                    mode=resolved_default.mode,
                    selected=resolved_default.selected,
                    reason="manifest_bad",
                    warnings=warnings,
                )
            if resolved_default.mode == "runs" and resolved_default.selected:
                selected = resolved_default.selected
                default_ok = is_success_like(selected.status)
                if not default_ok:
                    warnings.append("default_not_completed")
                if allow_failed_default or default_ok:
                    return ResolveResult(
                        mode="runs",
                        selected=selected,
                        reason="using_default",
                        warnings=warnings,
                    )
            else:
                warnings.append("default_missing")

    latest_id = get_latest_run_id(book_dir_path)
    latest_selected: Optional[SelectedRun] = None
    if latest_id:
        latest_path = run_dir(book_dir_path, latest_id)
        if latest_path.exists():
            manifest_path = run_manifest_path(book_dir_path, latest_id)
            job_path = run_job_path(book_dir_path, latest_id)
            data = None
            if manifest_path.exists():
                manifest_error = _manifest_error(manifest_path)
                if manifest_error:
                    job_data = _safe_read_json(job_path, {}) if job_path.exists() else None
                    selected = _build_selected_run(latest_id, latest_path, job_data)
                    warnings.append(f"manifest_unreadable:{manifest_error}")
                    return ResolveResult(
                        mode="runs",
                        selected=selected,
                        reason="manifest_bad",
                        warnings=warnings,
                    )
                data = _safe_read_json(manifest_path, {})
            elif job_path.exists():
                data = _safe_read_json(job_path, {})
            job_data = data if isinstance(data, dict) else None
            latest_selected = _build_selected_run(latest_id, latest_path, job_data)
        else:
            warnings.append("latest_run_missing")

    runs = list_runs(book_dir_path)
    if runs:
        for candidate in runs:
            if is_success_like(candidate.status):
                manifest_path = candidate.run_dir / "run_manifest.json"
                manifest_error = _manifest_error(manifest_path)
                if manifest_error:
                    warnings.append(f"manifest_unreadable:{manifest_error}")
                    return ResolveResult(
                        mode="runs",
                        selected=candidate,
                        reason="manifest_bad",
                        warnings=warnings,
                    )
                return ResolveResult(
                    mode="runs",
                    selected=candidate,
                    reason="fallback_latest_completed",
                    warnings=warnings,
                )
        if latest_selected:
            return ResolveResult(
                mode="runs",
                selected=latest_selected,
                reason="fallback_latest_any",
                warnings=warnings,
            )
        fallback = runs[0]
        manifest_path = fallback.run_dir / "run_manifest.json"
        manifest_error = _manifest_error(manifest_path)
        if manifest_error:
            warnings.append(f"manifest_unreadable:{manifest_error}")
            return ResolveResult(
                mode="runs",
                selected=fallback,
                reason="manifest_bad",
                warnings=warnings,
            )
        return ResolveResult(mode="runs", selected=fallback, reason="fallback_latest_any", warnings=warnings)
    if detect_legacy(book_dir_path):
        return ResolveResult(mode="legacy", selected=None, reason="legacy_mode", warnings=warnings)
    return ResolveResult(mode="missing", selected=None, reason="missing_all", warnings=warnings)


def resolve_explicit_run(book_dir_path: Path, run_id: str) -> ResolveResult:
    warnings: List[str] = []
    run_path = run_dir(book_dir_path, run_id)
    if not run_path.exists():
        selected = SelectedRun(run_id=run_id, run_dir=run_path, status="unknown")
        return ResolveResult(mode="missing", selected=selected, reason="explicit_missing", warnings=["run_not_found"])

    manifest_path = run_manifest_path(book_dir_path, run_id)
    job_path = run_job_path(book_dir_path, run_id)
    data = None
    if manifest_path.exists():
        data, manifest_error = _read_json_with_error(manifest_path)
        if manifest_error:
            warnings.append(f"manifest_unreadable:{manifest_error}")
            job_data = _safe_read_json(job_path, {}) if job_path.exists() else {}
            selected = _build_selected_run(run_id, run_path, job_data)
            return ResolveResult(mode="runs", selected=selected, reason="manifest_bad", warnings=warnings)
    elif job_path.exists():
        data = _safe_read_json(job_path, {})
    if not isinstance(data, dict):
        warnings.append("explicit_run_no_manifest")
        data = {}
    selected = _build_selected_run(run_id, run_path, data)
    return ResolveResult(mode="runs", selected=selected, reason="explicit", warnings=warnings)


def format_resolve_banner(res: ResolveResult) -> tuple[str, str]:
    """
    return (level, message)
    level: "ok" | "warn" | "error" | "info"
    """
    selected = res.selected
    run_id = selected.run_id if selected else "-"
    status = selected.status if selected else "unknown"

    def _status_note(value: RunStatus) -> str:
        if value == "partial":
            return " (partial)"
        if value == "failed":
            return " (failed)"
        if value == "canceled":
            return " (canceled)"
        if value == "running":
            return " (running)"
        if value == "unknown":
            return " (status=unknown)"
        return ""

    def _level_for_status(value: RunStatus) -> str:
        if value in {"completed"}:
            return "ok"
        if value == "partial":
            return "warn"
        if value == "failed":
            return "error"
        if value == "canceled":
            return "info"
        if value == "running":
            return "info"
        return "warn"

    level = _level_for_status(status) if selected else "error"
    note = _status_note(status) if selected else ""

    if res.reason == "using_default":
        if not selected:
            return ("error", "Default run not found")
        return (level, f"Using default run {run_id}{note}")
    if res.reason == "fallback_latest_completed":
        if selected:
            return (level, f"Using latest completed run {run_id}{note}")
        return ("error", "No completed runs found")
    if res.reason == "fallback_latest_any":
        if selected:
            return (level, f"Using latest run {run_id}{note}")
        return ("error", "No outputs found")
    if res.reason == "latest_file":
        if not selected:
            return ("error", "No outputs found")
        return (level, f"Using latest run {run_id}{note}")
    if res.reason == "latest_manifest":
        if selected:
            return (level, f"Using newest run {run_id}{note}")
        return ("error", "No outputs found")
    if res.reason == "legacy_mode":
        return ("warn", "Runs not found; using legacy outputs")
    if res.reason == "explicit":
        return (level, f"Using explicit run {run_id}{note}")
    if res.reason == "manifest_bad":
        if selected:
            return ("error", f"Run manifest unreadable for {run_id}{note}")
        return ("error", "Run manifest unreadable")
    if res.reason == "explicit_missing":
        return ("error", f"Explicit run {run_id} not found")
    if res.reason == "missing_all":
        return ("error", "No outputs found")

    if selected:
        return (level, f"Using run {run_id}{note}")
    return ("error", "No outputs found")


def resolve_legacy_artifact(book_dir_path: Path, name: str) -> Optional[Path]:
    try:
        filename = _artifact_filename(name)
    except KeyError:
        return None
    if not filename:
        return None
    path = book_dir_path / filename
    return path if path.exists() else None


def resolve_artifact(
    book_dir_path: Path,
    name: str,
    run_id: Optional[str] = None,
    prefer: str = "default",
) -> Optional[Path]:
    try:
        filename = _artifact_filename(name)
    except KeyError:
        return None
    if not filename:
        return None
    if filename == "metadata_summary.json":
        return metadata_summary_path(book_dir_path)
    if filename == "metadata.json":
        if run_id:
            return run_metadata_path(book_dir_path, run_id)
        resolved = choose_run(book_dir_path, prefer=prefer)
        if resolved.mode == "runs" and resolved.selected:
            return run_metadata_path(book_dir_path, resolved.selected.run_id)
        return None
    if run_id:
        return run_artifacts_dir(book_dir_path, run_id) / filename
    resolved = choose_run(book_dir_path, prefer=prefer)
    if resolved.mode == "legacy":
        return resolve_legacy_artifact(book_dir_path, filename)
    if resolved.mode == "runs" and resolved.selected:
        return run_artifacts_dir(book_dir_path, resolved.selected.run_id) / filename
    return None


def artifact_exists(
    book_dir_path: Path,
    name: str,
    run_id: Optional[str] = None,
    prefer: str = "default",
) -> bool:
    path = resolve_artifact(book_dir_path, name, run_id=run_id, prefer=prefer)
    return bool(path and path.exists())


def iter_artifacts(
    book_dir_path: Path,
    run_id: str,
    names: Iterable[str],
) -> Dict[str, Optional[Path]]:
    results: Dict[str, Optional[Path]] = {}
    for name in names:
        results[name] = resolve_artifact(book_dir_path, name, run_id=run_id)
    return results


def _lock_path(book_dir_path: Path) -> Path:
    return book_dir_path / LOCK_FILENAME


def is_locked(book_dir_path: Path) -> bool:
    return _lock_path(book_dir_path).exists()


def acquire_book_lock(book_dir_path: Path, run_id: str) -> None:
    lock_path = _lock_path(book_dir_path)
    if lock_path.exists():
        payload = _safe_read_json(lock_path, {})
        if isinstance(payload, dict) and payload.get("run_id") == run_id:
            return
        raise RuntimeError(f"book is locked by another run: {lock_path}")
    payload = {
        "run_id": run_id,
        "pid": os.getpid(),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    _atomic_write_json(lock_path, payload)


def release_book_lock(book_dir_path: Path, run_id: str) -> None:
    lock_path = _lock_path(book_dir_path)
    if not lock_path.exists():
        return
    payload = _safe_read_json(lock_path, {})
    if isinstance(payload, dict) and payload.get("run_id") == run_id:
        lock_path.unlink(missing_ok=True)


def wipe_book_runs(book_dir_path: Path, keep_run_ids: Optional[set[str]] = None) -> None:
    if is_locked(book_dir_path):
        raise RuntimeError(f"book is locked: {_lock_path(book_dir_path)}")
    keep_run_ids = keep_run_ids or set()
    runs_path = runs_dir(book_dir_path)
    if not runs_path.exists():
        return
    for run_path in runs_path.iterdir():
        if not run_path.is_dir():
            continue
        if run_path.name in keep_run_ids:
            continue
        shutil.rmtree(run_path)


def set_default_run_id(book_dir_path: Path, run_id: Optional[str]) -> None:
    metadata = _safe_read_json(metadata_summary_path(book_dir_path), {})
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.setdefault("book", book_dir_path.name)
    metadata["default_run_id"] = run_id
    metadata.setdefault("generated_at", datetime.now(timezone.utc).isoformat())
    _atomic_write_json(metadata_summary_path(book_dir_path), metadata, fsync=True)
    if run_id:
        manifest_path = run_manifest_path(book_dir_path, str(run_id))
        if manifest_path.exists():
            manifest = _safe_read_json(manifest_path, {})
            if not isinstance(manifest, dict):
                manifest = {}
            manifest["default_selected_at"] = datetime.now(timezone.utc).isoformat()
            _atomic_write_json(manifest_path, manifest)
