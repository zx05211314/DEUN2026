from __future__ import annotations

import time
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import streamlit as st

from app.mode import require_dev

from app.jobs_ui import db_read, formatters, run_manifest
from app.utils import fs, resolver


st.set_page_config(page_title="任務列表（Runs）", layout="wide")
require_dev()
settings = formatters.ensure_settings()

db_path = Path(settings["db_path"])
output_root = Path(settings["output_root"])

st.title("任務列表（Runs）")

tabs = st.tabs(["Pipeline runs", "Queue jobs", "Legacy mode"])

with tabs[0]:
    st.markdown("### Run status")
    run_statuses = ["running", "success", "completed", "partial", "failed", "canceled"]

    filter_cols = st.columns(2)
    status_filter = filter_cols[0].multiselect(
        "Status",
        options=run_statuses,
        default=[],
        key="run_status_filter",
    )
    book_query = filter_cols[1].text_input("Book name contains", key="run_book_query")

    limit = int(settings["jobs_limit"])
    runs = run_manifest.list_job_manifests(
        output_root,
        status=status_filter,
        book_query=book_query,
        limit=limit,
    )

    status_counts = {}
    for run in runs:
        status = run.get("status") or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1

    cols = st.columns(len(run_statuses))
    for idx, status in enumerate(run_statuses):
        cols[idx].metric(status, status_counts.get(status, 0))

    rows = []
    for run in runs:
        run_id = run.get("run_id") or "-"
        book_name = run.get("book") or "-"
        errors = run.get("errors") if isinstance(run.get("errors"), list) else []
        artifacts = run.get("artifacts") if isinstance(run.get("artifacts"), list) else []
        started_at = run.get("start_time") or run.get("started_at")
        ended_at = run.get("end_time") or run.get("ended_at")
        rows.append(
            {
                "run_id": run_id,
                "run_id_short": formatters.short_id(run_id),
                "status": run.get("status") or "unknown",
                "book": book_name,
                "pipeline_version": run.get("pipeline_version") or "-",
                "git_commit": run.get("git_sha") or run.get("git_commit") or "-",
                "started_at": formatters.format_iso(started_at),
                "ended_at": formatters.format_iso(ended_at),
                "artifacts": len(artifacts),
                "errors": len(errors),
            }
        )

    df = pd.DataFrame(rows)
    if not df.empty:
        df["open"] = df.apply(
            lambda row: f"?page=20_run_detail&book={quote(str(row['book']))}&run_id={quote(str(row['run_id']))}",
            axis=1,
        )
        df_display = df.drop(columns=["run_id"])

    st.markdown("### Pipeline runs")
    if df.empty:
        st.info("No pipeline runs matched the current filters.")
    else:
        if hasattr(st, "column_config"):
            st.dataframe(
                df_display,
                column_config={
                    "open": st.column_config.LinkColumn("open", display_text="view"),
                },
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.dataframe(df_display, hide_index=True, use_container_width=True)

        run_keys = [f"{row['book']}::{row['run_id']}" for row in rows]
        select_cols = st.columns([2, 1])
        selected = select_cols[0].selectbox(
            "Open run detail",
            options=run_keys,
            format_func=lambda value: value.replace("::", " | "),
        )
        if select_cols[1].button("Open", key="open_run_detail_button"):
            book_name, run_id = selected.split("::", 1)
            formatters.set_query_params(book=book_name, run_id=run_id)
            if hasattr(st, "switch_page"):
                st.switch_page("pages_dev/20_run_detail.py")
            else:
                st.info("Open the Job Detail page and select the run.")

with tabs[1]:
    try:
        status_counts = db_read.get_status_counts(db_path)
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.info("Queue job data is unavailable.")
    else:
        statuses = ["queued", "running", "succeeded", "partial", "failed", "canceled"]
        cols = st.columns(len(statuses))
        for idx, status in enumerate(statuses):
            cols[idx].metric(status, status_counts.get(status, 0))

        st.markdown("### Filters")
        filter_cols = st.columns(4)
        status_filter = filter_cols[0].multiselect(
            "Status",
            options=statuses,
            default=[],
            key="queue_status_filter",
        )
        book_query = filter_cols[1].text_input("Book name contains", key="queue_book_query")
        runner_query = filter_cols[2].text_input("Worker (runner_id)")
        only_actionable = filter_cols[3].checkbox("Only actionable", value=False)

        filter_cols = st.columns(2)
        sort_key = filter_cols[0].selectbox(
            "Sort",
            options=["updated_desc", "next_run_asc", "created_desc", "id_desc"],
            format_func=lambda v: v.replace("_", " "),
        )
        window_minutes = filter_cols[1].number_input(
            "Event window (minutes)",
            min_value=1,
            max_value=1440,
            value=10,
        )
        limit = int(settings["jobs_limit"])

        filters = {
            "status": status_filter,
            "book_query": book_query,
            "runner_id": runner_query,
            "only_actionable": only_actionable,
        }

        jobs = db_read.get_jobs(db_path, filters, sort_key, int(limit), 0)

        summary_since = time.time() - (float(window_minutes) * 60)
        recent_counts = db_read.get_event_counts(
            db_path,
            summary_since,
            ["job_timeout", "job_retry_scheduled", "job_failed"],
        )

        st.markdown("### Recent events")
        summary_cols = st.columns(3)
        summary_cols[0].metric("Timeouts", recent_counts.get("job_timeout", 0))
        summary_cols[1].metric("Retries", recent_counts.get("job_retry_scheduled", 0))
        summary_cols[2].metric("Failures", recent_counts.get("job_failed", 0))

        rows = []
        for job in jobs:
            rows.append(
                {
                    "id": job.get("id"),
                    "id_short": formatters.short_id(job.get("id")),
                    "status": job.get("status"),
                    "book_name": job.get("book_name"),
                    "attempts": f"{job.get('attempts')}/{job.get('max_attempts')}",
                    "next_run_at": formatters.format_ts(job.get("next_run_at")),
                    "leased_by": job.get("runner_id") or "-",
                    "prompt_version": job.get("prompt_version") or "-",
                    "updated_at": formatters.format_ts(job.get("updated_at")),
                    "last_error": formatters.truncate(job.get("last_error"), 120),
                }
            )

        df = pd.DataFrame(rows)
        if not df.empty:
            df["open"] = df["id"].apply(lambda x: f"?page=20_run_detail&job_id={x}")
            df_display = df.drop(columns=["id"])

        st.markdown("### Jobs")
        if df.empty:
            st.info("No jobs matched the current filters.")
        else:
            if hasattr(st, "column_config"):
                st.dataframe(
                    df_display,
                    column_config={
                        "open": st.column_config.LinkColumn("open", display_text="view"),
                    },
                    hide_index=True,
                    use_container_width=True,
                )
            else:
                st.dataframe(df_display, hide_index=True, use_container_width=True)

            job_ids = [row["id"] for row in rows]
            select_cols = st.columns([2, 1])
            selected = select_cols[0].selectbox("Open job detail", options=job_ids, format_func=str)
            if select_cols[1].button("Open", key="open_job_detail_button"):
                formatters.set_query_params(job_id=str(selected))
                if hasattr(st, "switch_page"):
                    st.switch_page("pages_dev/20_run_detail.py")
                else:
                    st.info("Open the Job Detail page and select the job id.")

with tabs[2]:
    st.error("Legacy mode: outputs are stored directly under output/<book>/ and may be inconsistent.")
    legacy_books = []
    for book_dir in fs.iterdir(output_root):
        if not fs.is_dir(book_dir):
            continue
        if resolver.detect_legacy(book_dir):
            legacy_books.append(book_dir.name)
    if not legacy_books:
        st.info("No legacy outputs detected.")
    else:
        rows = [{"book": name, "path": str(output_root / name)} for name in sorted(legacy_books)]
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
