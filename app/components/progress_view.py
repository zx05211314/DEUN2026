from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

import streamlit as st

from app.jobs_ui import log_tail, paths as job_paths
from app.utils import resolver
from app.utils.ui_context import UIContext


def _safe_read_json(path: Path) -> Dict[str, Any]:
    if not path or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_progress(payload: Dict[str, Any]) -> Dict[str, Any]:
    status = str(payload.get("status") or "")
    current_stage = str(payload.get("current_stage") or payload.get("stage") or "")
    stage_idx = int(payload.get("stage_idx") or 0)
    stage_total = int(payload.get("stage_total") or 0)
    message = str(payload.get("message") or "")
    updated_at = str(payload.get("updated_at") or "")

    pct = payload.get("pct")
    pct_known = True
    if pct is None:
        if stage_total:
            pct = int(stage_idx / stage_total * 100)
        else:
            pct = payload.get("percent")
            if pct is None:
                pct_known = False
    try:
        pct_val = float(pct) if pct is not None else 0.0
    except Exception:
        pct_val = 0.0
        pct_known = False
    if pct_val < 0:
        pct_val = 0.0
    if pct_val > 100:
        pct_val = 100.0

    completed = payload.get("completed_stages")
    if not isinstance(completed, list):
        completed = []

    return {
        "status": status,
        "current_stage": current_stage,
        "stage_idx": stage_idx,
        "stage_total": stage_total,
        "pct": pct_val,
        "pct_known": pct_known,
        "message": message,
        "updated_at": updated_at,
        "completed_stages": completed,
    }


def read_progress_snapshot(path: Path) -> Optional[Dict[str, Any]]:
    payload = _safe_read_json(path)
    if not payload:
        return None
    return _normalize_progress(payload)


def _progress_path_for_run(book_root: Path, run_id: str) -> Optional[Path]:
    if not run_id:
        return None
    return resolver.run_dir(book_root, run_id) / "progress.json"


def _log_path_for_run(book_root: Path, run_id: str) -> Optional[Path]:
    manifest_path = resolver.run_manifest_path(book_root, run_id)
    manifest = _safe_read_json(manifest_path)
    job_id = manifest.get("job_id")
    if not job_id:
        return None
    try:
        return job_paths.log_path(book_root.parent, book_root.name, int(job_id))
    except Exception:
        return None


def render_progress_panel(
    context: UIContext,
    *,
    run_id: Optional[str] = None,
    auto_refresh: bool = False,
    refresh_seconds: float = 1.5,
    show_log_tail: bool = True,
    max_log_lines: int = 80,
    allow_resolve: bool = True,
) -> None:
    target_run_id = run_id or context.lock_run_id or context.chosen_run_id
    if not target_run_id:
        st.info("No run selected yet.")
        return

    progress_path = _progress_path_for_run(context.book_root, target_run_id)
    if progress_path and not progress_path.exists() and allow_resolve:
        if context.is_locked and context.lock_run_id and context.lock_run_id != target_run_id:
            target_run_id = context.lock_run_id
            progress_path = _progress_path_for_run(context.book_root, target_run_id)
        if progress_path and not progress_path.exists():
            resolved = resolver.choose_run(context.book_root, prefer="default")
            if resolved.selected:
                target_run_id = resolved.selected.run_id
                progress_path = _progress_path_for_run(context.book_root, target_run_id)

    payload = _safe_read_json(progress_path) if progress_path else {}
    snapshot = _normalize_progress(payload) if payload else None

    if context.is_locked and context.lock_run_id:
        st.caption(f"Active run: {context.lock_run_id}")

    if not snapshot:
        st.progress(0.0, text="Progress not available yet.")
        if auto_refresh and context.is_locked:
            time.sleep(refresh_seconds)
            if hasattr(st, "rerun"):
                st.rerun()
            else:
                st.experimental_rerun()
        return

    pct = snapshot["pct"]
    pct_known = snapshot.get("pct_known", True)
    stage = snapshot["current_stage"] or "starting"
    stage_idx = snapshot["stage_idx"]
    stage_total = snapshot["stage_total"]
    message = snapshot["message"]
    updated_at = snapshot["updated_at"]
    status = snapshot["status"] or "unknown"

    stage_bits = []
    if stage:
        stage_bits.append(f"stage={stage}")
    if stage_total:
        stage_bits.append(f"step {stage_idx}/{stage_total}")
    if message:
        stage_bits.append(message)
    label = " | ".join(stage_bits) if stage_bits else "running"
    if pct_known:
        st.progress(pct / 100.0, text=label)
    else:
        st.info(f"Progress: unknown | {label}")
    if updated_at:
        st.caption(f"Last update: {updated_at}")
    if status:
        st.caption(f"Status: {status}")

    if show_log_tail and status in {"running", "failed", "partial", "canceled"}:
        log_path = context.log_path if target_run_id == context.chosen_run_id else _log_path_for_run(
            context.book_root, target_run_id
        )
        if log_path:
            lines = log_tail.read_tail_lines(log_path, max_log_lines)
            if lines:
                st.code("\n".join(lines))

    if auto_refresh and status in {"running", "starting"}:
        time.sleep(refresh_seconds)
        if hasattr(st, "rerun"):
            st.rerun()
        else:
            st.experimental_rerun()
