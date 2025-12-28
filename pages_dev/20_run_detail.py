from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

import streamlit as st

from app.mode import require_dev

from app.jobs_ui import cli_actions, db_read, formatters, log_tail, paths, run_manifest
from app.utils import resolver


def _first_param(value: Any) -> Any:
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _render_inputs_fingerprint_components(payload: Dict[str, Any]) -> None:
    components = payload.get("inputs_fingerprint_components")
    if not isinstance(components, dict) or not components:
        st.info("Inputs fingerprint components not recorded.")
        return
    rows = []
    for key in sorted(components.keys()):
        rows.append({"key": key, "value": components.get(key)})
    st.dataframe(rows, hide_index=True, use_container_width=True)


def _render_run_detail(job: Dict[str, Any]) -> None:
    run_id = job.get("run_id") or "-"
    book_name = job.get("book") or "-"
    status = job.get("status") or "unknown"
    started_at = job.get("start_time") or job.get("started_at")
    ended_at = job.get("end_time") or job.get("ended_at")

    st.title(f"任務詳情（Run {run_id}）")

    header_cols = st.columns(3)
    with header_cols[0]:
        st.markdown(formatters.status_badge(status), unsafe_allow_html=True)
        st.write(f"Book: {book_name}")
        st.write(f"Run id: {run_id}")

    with header_cols[1]:
        st.write(f"Pipeline: {job.get('pipeline_version') or '-'}")
        st.write(f"Git commit: {job.get('git_sha') or job.get('git_commit') or '-'}")
        st.write(f"Started: {formatters.format_iso(started_at)}")
        st.write(f"Ended: {formatters.format_iso(ended_at)}")

    input_info = job.get("input") if isinstance(job.get("input"), dict) else {}
    with header_cols[2]:
        st.write(f"Input path: {input_info.get('path') or '-'}")
        st.write(f"Input sha256: {input_info.get('sha256') or '-'}")
        st.write(f"Input bytes: {input_info.get('bytes') or '-'}")

    manifest_path = job.get("_path") or "-"
    st.caption(f"Run manifest: {manifest_path}")

    with st.expander("Params", expanded=False):
        st.json(job.get("params") or {})

    with st.expander("Inputs fingerprint components", expanded=False):
        _render_inputs_fingerprint_components(job)

    tabs = st.tabs(["Stages", "Artifacts", "Errors", "Run Manifest"])

    with tabs[0]:
        stages = job.get("stages") if isinstance(job.get("stages"), list) else []
        if not stages:
            st.info("No stage data recorded.")
        else:
            rows: List[Dict[str, Any]] = []
            for stage in stages:
                rows.append(
                    {
                        "id": stage.get("id") or stage.get("name"),
                        "name": stage.get("name") or "-",
                        "status": stage.get("status") or "unknown",
                        "started_at": formatters.format_iso(stage.get("started_at")),
                        "ended_at": formatters.format_iso(stage.get("ended_at") or stage.get("finished_at")),
                        "cache_hit": stage.get("cache_hit"),
                        "cache_reason": stage.get("cache_reason") or "-",
                    }
                )
            st.dataframe(rows, hide_index=True, use_container_width=True)

    with tabs[1]:
        artifacts = job.get("artifacts") if isinstance(job.get("artifacts"), list) else []
        if not artifacts:
            st.info("No artifacts recorded for this run.")
        else:
            rows = []
            for artifact in artifacts:
                rows.append(
                    {
                        "name": artifact.get("name") or "-",
                        "path": artifact.get("path") or "-",
                        "required": artifact.get("required"),
                        "exists": artifact.get("exists"),
                        "missing_reason": artifact.get("missing_reason"),
                        "size": artifact.get("size"),
                        "hash": artifact.get("hash"),
                        "schema": artifact.get("schema_version"),
                    }
                )
            st.dataframe(rows, hide_index=True, use_container_width=True)

            available = [a for a in artifacts if a.get("exists")]
            if available:
                st.subheader("Download")
                choices = {
                    f"{a.get('name') or a.get('filename') or a.get('path')}": a for a in available
                }
                selected_key = st.selectbox("Artifact", options=list(choices.keys()))
                selected_artifact = choices.get(selected_key, {})
                book_root = resolver.book_dir(output_root, str(book_name))
                run_dir = resolver.run_dir(book_root, str(run_id))
                candidate = None
                run_relpath = selected_artifact.get("run_relpath")
                book_relpath = selected_artifact.get("book_relpath")
                legacy_path = selected_artifact.get("path")
                if run_relpath:
                    candidate = run_dir / str(run_relpath)
                elif book_relpath:
                    candidate = book_root / str(book_relpath)
                elif legacy_path:
                    candidate = run_dir / str(legacy_path)
                if candidate and candidate.exists():
                    payload = None
                    try:
                        payload = candidate.read_bytes()
                    except Exception:
                        payload = None
                    st.download_button(
                        "Download artifact",
                        data=payload or b"",
                        file_name=candidate.name,
                        disabled=payload is None,
                    )
                    if payload is None:
                        st.caption("Read failed; file may be locked or missing.")
                else:
                    st.info("Artifact file not found on disk.")

    with tabs[2]:
        errors = job.get("errors") if isinstance(job.get("errors"), list) else []
        if not errors:
            st.info("No errors recorded for this run.")
        else:
            rows = []
            for idx, err in enumerate(errors):
                rows.append(
                    {
                        "index": idx,
                        "type": err.get("type") or "unknown",
                        "error_code": err.get("error_code") or "-",
                        "stage": err.get("stage") or "-",
                        "message": formatters.truncate(err.get("message"), 120),
                        "hint": formatters.truncate(err.get("hint"), 120),
                        "occurred_at": formatters.format_iso(err.get("occurred_at")),
                    }
                )
            st.dataframe(rows, hide_index=True, use_container_width=True)

            selected = st.selectbox(
                "Show error details",
                options=list(range(len(errors))),
                format_func=lambda i: f"{errors[i].get('type')} | {errors[i].get('stage')}",
            )
            selected_err = errors[selected]
            st.write(f"Type: {selected_err.get('type') or 'unknown'}")
            st.write(f"Error code: {selected_err.get('error_code') or '-'}")
            st.write(f"Stage: {selected_err.get('stage') or '-'}")
            st.write(f"Message: {selected_err.get('message') or '-'}")
            st.write(f"Hint: {selected_err.get('hint') or '-'}")
            trace = selected_err.get("traceback")
            if trace:
                st.code(trace)

    with tabs[3]:
        _render_inputs_fingerprint_components(job)
        st.json(job)


st.set_page_config(page_title="任務詳情（Run Detail）", layout="wide")
require_dev()
settings = formatters.ensure_settings()

db_path = Path(settings["db_path"])
output_root = Path(settings["output_root"])

params = formatters.get_query_params()
job_id_raw = _first_param(params.get("job_id"))
run_id_raw = _first_param(params.get("run_id"))
book_raw = _first_param(params.get("book"))

if run_id_raw:
    run_job: Dict[str, Any] = {}
    if not book_raw:
        for candidate in run_manifest.list_job_manifests(output_root, limit=0):
            if candidate.get("run_id") == run_id_raw:
                run_job = candidate
                book_raw = candidate.get("book")
                break
    if book_raw and not run_job:
        run_job = run_manifest.get_job_manifest(output_root, str(book_raw), str(run_id_raw))
    if not run_job:
        st.error("Run not found.")
        st.stop()
    _render_run_detail(run_job)
    st.stop()

if not job_id_raw:
    st.info("Select a job from the Jobs page.")
    st.stop()

try:
    job_id = int(job_id_raw)
except Exception:
    st.error("Invalid job_id query parameter.")
    st.stop()

try:
    job = db_read.get_job(db_path, job_id)
except FileNotFoundError as exc:
    st.error(str(exc))
    st.stop()

if not job:
    st.error("Job not found.")
    st.stop()

book_name = job.get("book_name", "")
book_root = resolver.book_dir(output_root, book_name)
default_run_id = resolver.get_default_run_id(book_root)
run_job_manifest = None
if book_name:
    candidates = run_manifest.list_job_manifests(output_root, book_query=book_name, limit=0)
    for candidate in candidates:
        if str(candidate.get("job_id") or "") == str(job_id):
            run_job_manifest = candidate
            break
run_id_for_manifest = run_job_manifest.get("run_id") if run_job_manifest else None
manifest_path = run_job_manifest.get("_path") if run_job_manifest else "-"
artifacts_dir = resolver.run_artifacts_dir(book_root, run_id_for_manifest) if run_id_for_manifest else None
log_path = paths.log_path(output_root, book_name, job_id)

st.title(f"任務詳情（Job {job_id}）")

header_cols = st.columns(3)
with header_cols[0]:
    st.markdown(formatters.status_badge(job.get("status", "unknown")), unsafe_allow_html=True)
    st.write(f"Book: {book_name}")
    st.write(f"Attempts: {job.get('attempts')}/{job.get('max_attempts')}")
    st.write(f"Run id: {run_id_for_manifest or '-'}")

with header_cols[1]:
    st.write(f"Created: {formatters.format_ts(job.get('created_at'))}")
    st.write(f"Updated: {formatters.format_ts(job.get('updated_at'))}")
    st.write(f"Next run: {formatters.format_ts(job.get('next_run_at'))}")

with header_cols[2]:
    st.write(f"Runner: {job.get('runner_id') or '-'}")
    st.write(f"Lease until: {formatters.format_ts(job.get('lease_until'))}")
    st.write(f"Timeout sec: {job.get('timeout_sec')}")

st.caption(f"Manifest: {manifest_path}")
st.caption(f"Log: {log_path}")

if job.get("status") in {"queued", "retry"}:
    blocker = db_read.get_running_job_for_book(db_path, book_name)
    if blocker and blocker.get("id") != job_id:
        lease_until = formatters.format_ts(blocker.get("lease_until"))
        st.warning(f"Blocked by same-book mutex: job {blocker.get('id')} running until {lease_until}")

st.markdown("### Stage progress")
stage_rows: List[Dict[str, Any]] = []
if run_job_manifest and isinstance(run_job_manifest.get("stages"), list):
    for stage in run_job_manifest.get("stages"):
        stage_rows.append(
            {
                "stage": stage.get("id") or stage.get("name"),
                "status": stage.get("status"),
                "started_at": formatters.format_iso(stage.get("started_at")),
                "ended_at": formatters.format_iso(stage.get("ended_at") or stage.get("finished_at")),
            }
        )
if stage_rows:
    st.dataframe(stage_rows, hide_index=True, use_container_width=True)
else:
    st.info("Stage list not available yet.")

st.markdown("### Controls")
control_cols = st.columns(3)
can_cancel = job.get("status") in {"queued", "running", "retry"}
can_validate = job.get("status") in {"running", "succeeded", "partial"} and artifacts_dir is not None

if control_cols[0].button("Cancel", disabled=not can_cancel):
    st.session_state["last_action"] = cli_actions.cancel_job(job_id)

if control_cols[1].button("Validate", disabled=not can_validate):
    st.session_state["last_action"] = cli_actions.validate_output(artifacts_dir)

if control_cols[2].button("Refresh now"):
    if hasattr(st, "rerun"):
        st.rerun()
    else:
        st.experimental_rerun()

last_action = st.session_state.get("last_action")
if last_action:
    with st.expander("Last action", expanded=True):
        st.code(last_action.get("command", ""), language="bash")
        st.write(f"Exit code: {last_action.get('exit_code')}")
        st.text_area("stdout", value=last_action.get("stdout", ""), height=150)
        st.text_area("stderr", value=last_action.get("stderr", ""), height=150)

st.markdown("### Details")

tabs = st.tabs(["Events", "Log", "Outputs", "Run Manifest", "Spec"])

with tabs[0]:
    filter_cols = st.columns(3)
    level = filter_cols[0].selectbox("Level", options=["all", "error", "warning", "info"], index=0)
    stage_only = filter_cols[1].checkbox("Stage events only", value=False)
    event_filter = filter_cols[2].multiselect(
        "Event types",
        options=[
            "job_enqueued",
            "job_claimed",
            "job_running",
            "job_mutex_blocked",
            "pipeline_start",
            "stage_start",
            "stage_done",
            "stage_fail",
            "pipeline_exit",
            "job_succeeded",
            "job_retry_scheduled",
            "job_failed",
            "job_timeout",
            "job_kill_requested",
            "job_killed",
            "job_cancel_requested",
            "job_canceled",
            "pipeline_error",
        ],
    )

    event_types = list(event_filter)
    if stage_only:
        stage_events = ["stage_start", "stage_done", "stage_fail"]
        event_types = [evt for evt in stage_events if evt in event_types] or stage_events

    level_filter = None if level == "all" else level

    events = db_read.get_job_events(
        db_path,
        job_id,
        limit=int(settings["events_limit"]),
        event_types=event_types or None,
        level=level_filter,
    )

    if not events:
        st.info("No events found for this job.")
    else:
        rows = []
        for evt in events:
            payload = evt.get("payload") or {}
            cache_hit = ""
            cache_reason = ""
            if evt.get("event_type") == "stage_done":
                cache_hit = payload.get("cache_hit")
                cache_reason = payload.get("cache_reason")
            msg = payload.get("error") or payload.get("status") or ""
            rows.append(
                {
                    "id": evt.get("id"),
                    "ts": formatters.format_ts(evt.get("ts")),
                    "event": evt.get("event_type"),
                    "stage_id": evt.get("stage_id") or "-",
                    "level": evt.get("level"),
                    "cache_hit": cache_hit,
                    "cache_reason": cache_reason,
                    "message": formatters.truncate(msg, 80),
                }
            )

        st.dataframe(rows, hide_index=True, use_container_width=True)

        selected = st.selectbox("Show event details", options=[row["id"] for row in rows])
        selected_event = next((evt for evt in events if evt.get("id") == selected), None)
        if selected_event:
            st.json(selected_event.get("payload"))

with tabs[1]:
    line_count = st.slider("Lines", min_value=10, max_value=int(settings["max_log_lines"]), value=200)
    search = st.text_input("Search")
    follow = st.checkbox("Follow", value=False)

    lines = log_tail.read_tail_lines(log_path, line_count, int(settings["log_tail_bytes"]))
    if search:
        lines = [line for line in lines if search in line]

    if not lines:
        st.info("Log file is empty or missing.")
    else:
        st.code("\n".join(lines))

    if follow:
        time.sleep(float(settings["refresh_sec"]))
        if hasattr(st, "rerun"):
            st.rerun()
        else:
            st.experimental_rerun()

with tabs[2]:
    if not run_id_for_manifest:
        st.info("Run manifest not available for this job yet.")
    else:
        manifest = run_manifest.get_job_manifest(output_root, book_name, str(run_id_for_manifest))
        artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), list) else []
        if not artifacts:
            st.info("No artifacts recorded for this run.")
        else:
            rows = []
            for artifact in artifacts:
                rows.append(
                    {
                        "file": artifact.get("filename") or artifact.get("path") or "-",
                        "required": artifact.get("required"),
                        "present": artifact.get("exists"),
                        "missing_reason": artifact.get("missing_reason"),
                        "size": artifact.get("size"),
                    }
                )
            st.dataframe(rows, hide_index=True, use_container_width=True)

with tabs[3]:
    default_match = (
        "YES"
        if default_run_id and run_id_for_manifest and str(default_run_id) == str(run_id_for_manifest)
        else "NO"
    )
    st.caption(f"metadata.default_run_id == this_run_id ? {default_match}")
    if not run_id_for_manifest:
        st.info("Run manifest not available.")
    else:
        manifest = run_manifest.get_job_manifest(output_root, book_name, str(run_id_for_manifest))
        if not manifest:
            st.info("Run manifest not found.")
        else:
            st.caption(f"Run manifest: {manifest.get('_path') or '-'}")
            st.write(f"Run id: {manifest.get('run_id') or run_id_for_manifest}")
            st.write(f"Status: {manifest.get('status') or '-'}")
            st.write(f"Pipeline: {manifest.get('pipeline_version') or '-'}")
            st.write(f"Git commit: {manifest.get('git_sha') or manifest.get('git_commit') or '-'}")
            st.write(f"Started: {formatters.format_iso(manifest.get('start_time'))}")
            st.write(f"Ended: {formatters.format_iso(manifest.get('end_time'))}")

            input_info = manifest.get("input") if isinstance(manifest.get("input"), dict) else {}
            if input_info:
                st.write(f"Input path: {input_info.get('path') or '-'}")
                st.write(f"Input sha256: {input_info.get('sha256') or '-'}")
                st.write(f"Input bytes: {input_info.get('bytes') or '-'}")

            st.subheader("Params")
            st.json(manifest.get("params") or {})

            st.subheader("Inputs fingerprint components")
            _render_inputs_fingerprint_components(manifest)

            errors = manifest.get("errors") if isinstance(manifest.get("errors"), list) else []
            if errors:
                rows = []
                for idx, err in enumerate(errors):
                    if not isinstance(err, dict):
                        continue
                    rows.append(
                        {
                            "index": idx,
                            "type": err.get("type") or "unknown",
                            "error_code": err.get("error_code") or "-",
                            "stage": err.get("stage") or "-",
                            "message": formatters.truncate(err.get("message"), 120),
                            "hint": formatters.truncate(err.get("hint"), 120),
                            "occurred_at": formatters.format_iso(err.get("occurred_at")),
                        }
                    )
                if rows:
                    st.subheader("Errors")
                    st.dataframe(rows, hide_index=True, use_container_width=True)

            artifacts = manifest.get("artifacts") if isinstance(manifest.get("artifacts"), list) else []
            if artifacts:
                rows = []
                for artifact in artifacts:
                    if not isinstance(artifact, dict):
                        continue
                    display_path = (
                        artifact.get("book_relpath")
                        or artifact.get("run_relpath")
                        or artifact.get("path")
                        or "-"
                    )
                    rows.append(
                        {
                            "name": artifact.get("name") or "-",
                            "path": display_path,
                            "exists": artifact.get("exists"),
                            "n": artifact.get("n"),
                        }
                    )
                if rows:
                    st.subheader("Artifacts")
                    st.dataframe(rows, hide_index=True, use_container_width=True)

with tabs[4]:
    st.write(f"Prompt version: {job.get('prompt_version') or '-'}")
    st.write(f"Pipeline args: {job.get('params_json') or '-'}")
    params_data, ok = formatters.parse_json(job.get("params_json"))
    if ok:
        st.json(params_data)
    else:
        st.text(str(params_data))
