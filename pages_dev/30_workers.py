from __future__ import annotations

import time
from collections import defaultdict
from pathlib import Path

import streamlit as st

from app.mode import require_dev

from app.jobs_ui import db_read, formatters


st.set_page_config(page_title="Worker 狀態", layout="wide")
require_dev()
settings = formatters.ensure_settings()

db_path = Path(settings["db_path"])

st.title("Worker 狀態")

window_minutes = st.number_input("Summary window (minutes)", min_value=5, max_value=180, value=30)
since_ts = time.time() - (float(window_minutes) * 60)

try:
    events = db_read.get_worker_events(
        db_path,
        limit=int(settings["events_limit"]),
        since_ts=since_ts,
    )
except FileNotFoundError as exc:
    st.error(str(exc))
    st.stop()
except RuntimeError:
    st.warning("worker_events table not found. Run worker at least once.")
    st.stop()

if not events:
    st.info("No worker events in the selected window.")

summary = defaultdict(lambda: {"last_ts": None, "idle_count": 0, "last_idle_sleep": None})
for evt in events:
    worker_id = evt.get("worker_id") or "-"
    ts = evt.get("ts")
    if summary[worker_id]["last_ts"] is None or ts > summary[worker_id]["last_ts"]:
        summary[worker_id]["last_ts"] = ts
    if evt.get("event_type") == "worker_idle":
        summary[worker_id]["idle_count"] += 1
        sleep_val = (evt.get("payload") or {}).get("sleep_seconds")
        summary[worker_id]["last_idle_sleep"] = sleep_val

st.markdown("### Worker summary")
summary_rows = []
for worker_id, info in summary.items():
    summary_rows.append(
        {
            "worker_id": worker_id,
            "last_event_ts": formatters.format_ts(info.get("last_ts")),
            "idle_count": info.get("idle_count"),
            "last_idle_sleep": info.get("last_idle_sleep") or "-",
        }
    )

if summary_rows:
    st.dataframe(summary_rows, hide_index=True, use_container_width=True)

st.markdown("### Worker events")
filter_cols = st.columns(2)
worker_filter = filter_cols[0].selectbox(
    "Worker filter",
    options=["all"] + sorted({evt.get("worker_id") for evt in events if evt.get("worker_id")}),
)
event_filter = filter_cols[1].multiselect(
    "Event types",
    options=sorted({evt.get("event_type") for evt in events if evt.get("event_type")}),
)

filtered = []
for evt in events:
    if worker_filter != "all" and evt.get("worker_id") != worker_filter:
        continue
    if event_filter and evt.get("event_type") not in event_filter:
        continue
    filtered.append(evt)

rows = []
for evt in filtered:
    rows.append(
        {
            "ts": formatters.format_ts(evt.get("ts")),
            "worker_id": evt.get("worker_id"),
            "event": evt.get("event_type"),
        }
    )

if rows:
    st.dataframe(rows, hide_index=True, use_container_width=True)
    selected = st.selectbox("Show event details", options=list(range(len(filtered))))
    st.json(filtered[selected].get("payload"))
else:
    st.info("No worker events for the selected filters.")
