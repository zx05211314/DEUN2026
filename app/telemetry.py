from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import streamlit as st

from app.utils.data_loaders import sanitize_book_name


OUTPUT_ROOT = Path("output")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _settings_path(output_root: Path) -> Path:
    return output_root / "_telemetry" / "settings.json"


def _load_persisted(output_root: Path) -> bool:
    settings_path = _settings_path(output_root)
    if not settings_path.exists():
        return False
    try:
        payload = json.loads(settings_path.read_text(encoding="utf-8"))
        return bool(payload.get("enabled"))
    except Exception:
        return False


def is_enabled(output_root: Path = OUTPUT_ROOT) -> bool:
    if "telemetry_enabled" in st.session_state:
        return bool(st.session_state["telemetry_enabled"])
    enabled = _load_persisted(output_root)
    st.session_state["telemetry_enabled"] = enabled
    return enabled


def set_enabled(enabled: bool, *, output_root: Path = OUTPUT_ROOT, persist: bool = True) -> None:
    enabled = bool(enabled)
    st.session_state["telemetry_enabled"] = enabled
    if not persist:
        return
    settings_path = _settings_path(output_root)
    if enabled:
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "updated_at": _now_iso(),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    else:
        try:
            settings_path.unlink()
        except FileNotFoundError:
            pass
        except Exception:
            return


def _persist_opt_in(output_root: Path) -> None:
    set_enabled(bool(st.session_state.get("telemetry_enabled")), output_root=output_root, persist=True)


def render_opt_in_toggle(output_root: Path = OUTPUT_ROOT) -> bool:
    st.sidebar.markdown("### 回饋")
    if "telemetry_enabled" not in st.session_state:
        st.session_state["telemetry_enabled"] = _load_persisted(output_root)
    st.sidebar.checkbox(
        "允許儲存本機使用回饋（不會上傳）",
        key="telemetry_enabled",
        on_change=_persist_opt_in,
        args=(output_root,),
    )
    st.sidebar.caption("只會儲存在你電腦的 output 資料夾，不會上傳或分享。")
    return bool(st.session_state.get("telemetry_enabled"))


def _safe_book_name(book: Optional[str]) -> str:
    if not book:
        return "unknown"
    safe = sanitize_book_name(str(book))
    return safe or "unknown"


def _safe_mode() -> str:
    return "dev" if st.session_state.get("ui_mode") == "dev" else "user"


def _write_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False, default=str)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def log_event(
    event: str,
    book: Optional[str],
    *,
    run_id: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
    output_root: Path = OUTPUT_ROOT,
) -> bool:
    if not is_enabled(output_root):
        return False
    payload = {
        "ts": _now_iso(),
        "book": _safe_book_name(book),
        "run_id": run_id,
        "mode": _safe_mode(),
        "event": str(event),
        "meta": meta or {},
    }
    book_dir = output_root / payload["book"]
    _write_jsonl(book_dir / "telemetry" / "events.jsonl", payload)
    _write_jsonl(output_root / "_telemetry" / "index.jsonl", payload)
    return True


def log_event_once(
    key: str,
    event: str,
    book: Optional[str],
    *,
    run_id: Optional[str] = None,
    meta: Optional[dict[str, Any]] = None,
    output_root: Path = OUTPUT_ROOT,
) -> bool:
    state_key = f"telemetry_once::{key}"
    if st.session_state.get(state_key):
        return False
    if log_event(event, book, run_id=run_id, meta=meta, output_root=output_root):
        st.session_state[state_key] = True
        return True
    return False


def save_feedback(
    book: Optional[str],
    *,
    run_id: Optional[str],
    payload: dict[str, Any],
    output_root: Path = OUTPUT_ROOT,
) -> bool:
    if not is_enabled(output_root):
        return False
    safe_book = _safe_book_name(book)
    book_dir = output_root / safe_book
    feedback_path = book_dir / "telemetry" / "feedback.json"
    feedback_path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(payload)
    payload["book"] = safe_book
    payload["run_id"] = run_id
    payload["ts"] = payload.get("ts") or _now_iso()
    feedback_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return True


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except Exception:
                    continue
    except FileNotFoundError:
        return rows
    except Exception:
        return rows
    return rows


def load_events(output_root: Path = OUTPUT_ROOT) -> list[dict[str, Any]]:
    index_path = output_root / "_telemetry" / "index.jsonl"
    if index_path.exists():
        return _read_jsonl(index_path)

    rows: list[dict[str, Any]] = []
    if not output_root.exists():
        return rows
    for book_dir in output_root.iterdir():
        if not book_dir.is_dir():
            continue
        if book_dir.name.startswith("_"):
            continue
        events_path = book_dir / "telemetry" / "events.jsonl"
        if events_path.exists():
            rows.extend(_read_jsonl(events_path))
    return rows


def load_feedback(output_root: Path = OUTPUT_ROOT) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not output_root.exists():
        return rows
    for book_dir in output_root.iterdir():
        if not book_dir.is_dir():
            continue
        if book_dir.name.startswith("_"):
            continue
        feedback_path = book_dir / "telemetry" / "feedback.json"
        if not feedback_path.exists():
            continue
        try:
            payload = json.loads(feedback_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(payload, dict):
            payload.setdefault("book", book_dir.name)
            rows.append(payload)
    return rows


def load_aggregates(output_root: Path = OUTPUT_ROOT) -> dict[str, Any]:
    events = load_events(output_root)
    feedback = load_feedback(output_root)
    return {"events": events, "feedback": feedback}
