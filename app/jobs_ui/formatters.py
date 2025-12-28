from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Tuple

import streamlit as st

DEFAULT_SETTINGS = {
    "db_path": ".jobs/deun_jobs.sqlite",
    "output_root": "output",
    "refresh_sec": 2,
    "max_log_lines": 2000,
    "events_limit": 500,
    "jobs_limit": 200,
    "log_tail_bytes": 256 * 1024,
}

STATUS_COLORS = {
    "queued": "#bdbdbd",
    "running": "#1e88e5",
    "succeeded": "#2e7d32",
    "success": "#2e7d32",
    "completed": "#2e7d32",
    "partial": "#f9a825",
    "failed": "#c62828",
    "canceled": "#6d4c41",
    "retry": "#f9a825",
}


def ensure_settings() -> Dict[str, Any]:
    for key, value in DEFAULT_SETTINGS.items():
        if key not in st.session_state:
            st.session_state[key] = value

    with st.sidebar.expander("Settings", expanded=False):
        st.session_state["db_path"] = st.text_input("DB path", st.session_state["db_path"])
        st.session_state["output_root"] = st.text_input("Output root", st.session_state["output_root"])
        st.session_state["refresh_sec"] = int(
            st.number_input("Refresh seconds", min_value=1, max_value=60, value=int(st.session_state["refresh_sec"]))
        )
        st.session_state["jobs_limit"] = int(
            st.number_input("Jobs limit", min_value=10, max_value=1000, value=int(st.session_state["jobs_limit"]))
        )
        st.session_state["events_limit"] = int(
            st.number_input("Events limit", min_value=50, max_value=2000, value=int(st.session_state["events_limit"]))
        )
        st.session_state["max_log_lines"] = int(
            st.number_input("Max log lines", min_value=50, max_value=5000, value=int(st.session_state["max_log_lines"]))
        )
        st.session_state["log_tail_bytes"] = int(
            st.number_input("Log tail bytes", min_value=4096, max_value=1048576, value=int(st.session_state["log_tail_bytes"]))
        )

    return {key: st.session_state[key] for key in DEFAULT_SETTINGS}


def format_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return "-"


def format_iso(ts: Any) -> str:
    if not ts:
        return "-"
    try:
        value = str(ts).strip()
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def short_id(value: Any, length: int = 8) -> str:
    if value is None:
        return "-"
    text = str(value)
    return text[:length]


def truncate(text: Any, limit: int = 120) -> str:
    if text is None:
        return "-"
    value = str(text)
    return value if len(value) <= limit else value[: limit - 3] + "..."


def parse_json(raw: Any) -> Tuple[Any, bool]:
    if raw is None:
        return {}, True
    if isinstance(raw, (dict, list)):
        return raw, True
    try:
        return json.loads(str(raw)), True
    except Exception:
        return str(raw), False


def status_badge(status: str) -> str:
    color = STATUS_COLORS.get(status, "#9e9e9e")
    label = status or "unknown"
    return (
        f"<span style='background:{color};color:white;padding:2px 8px;"
        f"border-radius:12px;font-size:12px;'>{label}</span>"
    )


def get_query_params() -> Dict[str, Any]:
    if hasattr(st, "query_params"):
        return dict(st.query_params)
    return dict(st.experimental_get_query_params())


def set_query_params(**kwargs: Any) -> None:
    if hasattr(st, "query_params"):
        for key, value in kwargs.items():
            st.query_params[key] = value
    else:
        st.experimental_set_query_params(**kwargs)
