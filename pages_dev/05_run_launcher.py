from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Optional

import streamlit as st

from app.mode import require_dev

from app.jobs_ui import cli_actions, db_read, formatters, log_tail, paths, run_manifest
from app.utils import fs
from app.utils.data_loaders import sanitize_book_name, validate_novel_input


def _parse_job_id(text: str) -> Optional[int]:
    if not text:
        return None
    for token in reversed(text.split()):
        if token.isdigit():
            try:
                return int(token)
            except Exception:
                return None
    return None



def _worker_recent(db_path: Path, window_sec: int = 120) -> bool:
    since_ts = time.time() - window_sec
    try:
        events = db_read.get_worker_events(db_path, limit=1, since_ts=since_ts)
    except RuntimeError:
        return False
    return bool(events)



def _stage_rows_from_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stages: Dict[str, Dict[str, Any]] = {}
    for evt in events:
        stage_id = evt.get("stage_id") or "-"
        if stage_id == "-":
            continue
        payload = evt.get("payload") if isinstance(evt.get("payload"), dict) else {}
        status = payload.get("status") or evt.get("event_type")
        stages[stage_id] = {
            "stage": stage_id,
            "status": status,
            "event": evt.get("event_type"),
            "ts": formatters.format_ts(evt.get("ts")),
        }
    return list(stages.values())


def _find_run_manifest_for_job(
    output_root: Path,
    book_name: str,
    job_id: int,
) -> Optional[Dict[str, Any]]:
    candidates = run_manifest.list_job_manifests(output_root, book_query=book_name, limit=0)
    for candidate in candidates:
        if str(candidate.get("job_id") or "") == str(job_id):
            return candidate
    return None


st.set_page_config(page_title="分析啟動（Run Launcher）", layout="wide")
require_dev()
settings = formatters.ensure_settings()

db_path = Path(settings["db_path"])
output_root = Path(settings["output_root"])

st.title("分析啟動（Run Launcher）")

st.markdown("Use this page to enqueue a pipeline run and track progress.")

novels_dir = Path("novels")
existing_novels = [p.stem for p in novels_dir.glob("*.txt")] if fs.is_dir(novels_dir) else []

col_a, col_b = st.columns(2)
with col_a:
    selected_novel = st.selectbox("Select novel", options=[""] + sorted(existing_novels))
with col_b:
    uploaded_file = st.file_uploader("Upload novel (.txt)", type=["txt"])

book_name_input = st.text_input("Book name", value=selected_novel or "")
sanitized_book_name = sanitize_book_name(book_name_input)
if book_name_input and sanitized_book_name != book_name_input:
    st.info(f"Sanitized book name: {sanitized_book_name}")

novel_path = None
if selected_novel:
    candidate = novels_dir / f"{selected_novel}.txt"
    if fs.exists(candidate):
        novel_path = candidate

if uploaded_file and sanitized_book_name:
    novels_dir.mkdir(exist_ok=True)
    novel_path = novels_dir / f"{sanitized_book_name}.txt"
    novel_path.write_bytes(uploaded_file.getvalue())
    st.success(f"Uploaded to {novel_path}")

st.markdown("### Parameters")
param_cols = st.columns(3)
run_id = param_cols[0].text_input("Run id (optional)")
limit_chapters = param_cols[1].number_input("Limit chapters", min_value=1, value=100, step=1)
limit_sentences = param_cols[2].number_input("Limit sentences", min_value=50, value=10000, step=50)

mode = st.selectbox("Model mode", options=["full (zero-shot enabled)", "fast (no zero-shot)"], index=0)

st.markdown("### Skip stages")
skip_cols = st.columns(3)
skip_graphs = skip_cols[0].checkbox("Skip graphs", value=False)
skip_emotion_strength = skip_cols[1].checkbox("Skip emotion strength", value=False)
skip_character_rel = skip_cols[2].checkbox("Skip character relations", value=False)

skip_cols = st.columns(3)
skip_mission_timeline = skip_cols[0].checkbox("Skip mission timeline", value=False)
skip_speaker = skip_cols[1].checkbox("Skip speaker perspective", value=False)
skip_hybrid = skip_cols[2].checkbox("Skip hybrid inference", value=False)

flags: Dict[str, Any] = {
    "skip_graphs": skip_graphs,
    "skip_emotion_strength": skip_emotion_strength,
    "skip_character_rel": skip_character_rel,
    "skip_mission_timeline": skip_mission_timeline,
    "skip_speaker": skip_speaker,
    "skip_hybrid": skip_hybrid,
}
if mode.startswith("fast"):
    flags.update(
        {
            "skip_zero_shot_action": True,
            "skip_zero_shot_task": True,
            "skip_zero_shot_emotion": True,
            "skip_zero_shot_emotion_strength": True,
        }
    )

run_cols = st.columns([1, 2])
if run_cols[0].button("Run", type="primary"):
    is_valid, message, sanitized, resolved_path = validate_novel_input(book_name_input, novel_path)
    if not is_valid or not resolved_path:
        st.error(message)
    else:
        result = cli_actions.enqueue_job(
            book_name=sanitized,
            novel_path=resolved_path,
            run_id=run_id or None,
            limit_chapters=int(limit_chapters),
            limit_sentences=int(limit_sentences),
            flags=flags,
        )
        job_id = _parse_job_id(str(result.get("stdout", "")))
        if result.get("exit_code") != 0 or not job_id:
            st.error(result.get("stderr") or "Failed to enqueue job.")
        else:
            st.success(f"Job enqueued: {job_id}")
            st.session_state["launcher_job_id"] = job_id
            st.session_state["launcher_book"] = sanitized
            worker_result = cli_actions.start_worker_once()
            if worker_result.get("exit_code") != 0:
                st.warning("Auto-start worker failed. Please run `python -m scripts.job_runner worker`.")

st.markdown("### Progress")
job_id = st.session_state.get("launcher_job_id")
book_name = st.session_state.get("launcher_book")

if not job_id or not book_name:
    st.info("Enqueue a job to see progress here.")
    st.stop()

try:
    job = db_read.get_job(db_path, int(job_id))
except FileNotFoundError as exc:
    st.error(str(exc))
    st.stop()

if not job:
    st.info("Job not found yet.")
    st.stop()

status = job.get("status") or "unknown"
st.markdown(formatters.status_badge(status), unsafe_allow_html=True)
st.write(f"Job id: {job_id}")
st.write(f"Book: {book_name}")
st.write(f"Updated: {formatters.format_ts(job.get('updated_at'))}")

run_entry = _find_run_manifest_for_job(output_root, book_name, int(job_id))
run_id = run_entry.get("run_id") if run_entry else None
if run_id:
    st.write(f"Run id: {run_id}")

st.markdown("#### Stage progress")
stage_rows = []
if run_entry and isinstance(run_entry.get("stages"), list):
    for stage in run_entry.get("stages"):
        stage_rows.append(
            {
                "stage": stage.get("id") or stage.get("name"),
                "status": stage.get("status"),
                "started_at": formatters.format_iso(stage.get("started_at")),
                "ended_at": formatters.format_iso(stage.get("ended_at") or stage.get("finished_at")),
            }
        )
else:
    events = db_read.get_job_events(db_path, int(job_id), limit=200, event_types=["stage_start", "stage_done", "stage_fail"])
    stage_rows = _stage_rows_from_events(events)

if stage_rows:
    st.dataframe(stage_rows, hide_index=True, use_container_width=True)
else:
    st.info("No stage events yet.")

st.markdown("#### Log tail")
log_path = paths.log_path(output_root, book_name, int(job_id))
lines = log_tail.read_tail_lines(log_path, max_lines=100, tail_bytes=int(settings["log_tail_bytes"]))
if lines:
    st.code("\n".join(lines))
else:
    st.info("Log is empty or missing.")

if run_id:
    st.markdown("#### Artifacts")
if run_entry and run_id:
    open_cols = st.columns([1, 2])
    if open_cols[0].button("Open Artifacts"):
        formatters.set_query_params(book=book_name, run_id=run_id)
        if hasattr(st, "switch_page"):
            st.switch_page("pages_dev/20_run_detail.py")
        else:
            st.info("Open the Job Detail page to view artifacts.")

worker_recent = _worker_recent(db_path)
if status in {"queued", "retry"} and not worker_recent:
    kick_key = f"worker_autostart_{job_id}"
    if not st.session_state.get(kick_key):
        worker_result = cli_actions.start_worker_once()
        st.session_state[kick_key] = True
        if worker_result.get("exit_code") == 0:
            st.info("Worker auto-started for this job.")
        else:
            st.warning("Auto-start worker failed. Please run `python -m scripts.job_runner worker`.")
    else:
        st.info("No recent worker activity detected; waiting for worker to pick up the job.")
elif worker_recent:
    st.caption("Worker activity detected recently.")


auto_refresh = st.checkbox("Auto refresh", value=status in {"queued", "running", "retry"})
if auto_refresh and status in {"queued", "running", "retry"}:
    time.sleep(float(settings["refresh_sec"]))
    if hasattr(st, "rerun"):
        st.rerun()
    else:
        st.experimental_rerun()
