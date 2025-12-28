from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _progress_path(run_dir: str | Path) -> Path:
    return Path(run_dir) / "progress.json"


def _read_progress(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _pct_from_stage(stage_idx: int, stage_total: int) -> int:
    if stage_total <= 0:
        return 0
    pct = int(stage_idx / stage_total * 100)
    if pct < 0:
        return 0
    if pct > 100:
        return 100
    return pct


def _completed_stages(
    previous: Dict[str, Any],
    *,
    stage: str,
    stage_idx: int,
    status: str,
) -> List[str]:
    completed = list(previous.get("completed_stages") or [])
    prev_stage = str(previous.get("current_stage") or previous.get("stage") or "").strip()
    prev_idx = int(previous.get("stage_idx") or 0)

    if prev_stage and prev_stage != stage and stage_idx > prev_idx:
        if prev_stage not in completed:
            completed.append(prev_stage)
    if status in {"done", "partial", "completed"} and stage:
        if stage not in completed:
            completed.append(stage)
    return completed


def _progress_payload(
    *,
    status: str,
    stage: str,
    stage_idx: int,
    stage_total: int,
    percent: int,
    message: str,
    previous: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    previous = previous or {}
    completed = _completed_stages(previous, stage=stage, stage_idx=stage_idx, status=status)
    payload = {
        "status": status,
        "current_stage": stage,
        "completed_stages": completed,
        "pct": _pct_from_stage(int(stage_idx), int(stage_total)),
        "message": message,
        "updated_at": _now_iso(),
        # Backward-compatible fields.
        "stage": stage,
        "stage_idx": int(stage_idx),
        "stage_total": int(stage_total),
        "percent": int(percent),
    }
    return payload


def init_progress(
    run_dir: str | Path,
    stage_total: int,
    *,
    status: str = "starting",
    stage: str = "",
    stage_idx: int = 0,
    percent: int = 0,
    message: str = "",
) -> None:
    payload = _progress_payload(
        status=status,
        stage=stage,
        stage_idx=stage_idx,
        stage_total=stage_total,
        percent=percent,
        message=message,
        previous={},
    )
    try:
        _atomic_write_json(_progress_path(run_dir), payload)
    except Exception:
        pass


def update_progress(
    run_dir: str | Path,
    *,
    status: str,
    stage: str,
    stage_idx: int,
    stage_total: int,
    percent: int,
    message: str = "",
) -> None:
    path = _progress_path(run_dir)
    previous = _read_progress(path)
    payload = _progress_payload(
        status=status,
        stage=stage,
        stage_idx=stage_idx,
        stage_total=stage_total,
        percent=percent,
        message=message,
        previous=previous,
    )
    try:
        _atomic_write_json(path, payload)
    except Exception:
        pass


def finalize_progress(
    run_dir: str | Path,
    *,
    status: str = "done",
    stage: str = "",
    stage_idx: int = 0,
    stage_total: int = 0,
    percent: int = 100,
    message: str = "",
) -> None:
    path = _progress_path(run_dir)
    previous = _read_progress(path)
    payload = _progress_payload(
        status=status,
        stage=stage,
        stage_idx=stage_idx,
        stage_total=stage_total,
        percent=percent,
        message=message,
        previous=previous,
    )
    try:
        _atomic_write_json(path, payload)
    except Exception:
        pass
