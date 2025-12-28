from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from app.mode import require_dev

from app.jobs_ui import formatters, run_manifest
from app.utils import fs, resolver
from app.utils.sampling import (
    DEFAULT_MAX_BYTES_MB,
    DEFAULT_SAMPLE_LIMIT,
    DEFAULT_SAMPLE_MODE,
    DEFAULT_SAMPLE_SEED,
)
from scripts.quality_report import load_or_compute_book_report


st.set_page_config(page_title="品質面板（Quality）", layout="wide")
require_dev()
settings = formatters.ensure_settings()
output_root = Path(settings["output_root"])

st.title("品質面板（Quality）")

books = [p.name for p in fs.iterdir(output_root) if fs.is_dir(p)]
book = st.selectbox("Book", options=[""] + sorted(books))
if not book:
    st.info("Select a book to view quality metrics.")
    st.stop()

runs = run_manifest.list_job_manifests(output_root, book_query=book, limit=0)
runs = [run for run in runs if run.get("book") == book]
if not runs:
    st.info("No runs found for this book.")
    st.stop()

control_cols = st.columns(4)
limit = control_cols[0].number_input("Limit", min_value=1000, value=DEFAULT_SAMPLE_LIMIT, step=1000)
sample_mode = control_cols[1].selectbox(
    "Sample mode",
    options=["head", "stride", "reservoir"],
    index=["head", "stride", "reservoir"].index(DEFAULT_SAMPLE_MODE),
)
seed = control_cols[2].number_input("Seed", min_value=0, value=DEFAULT_SAMPLE_SEED, step=1)
max_bytes = control_cols[3].number_input("Max MB", min_value=1, value=DEFAULT_MAX_BYTES_MB, step=5)

use_cache = st.checkbox("Use cached report when available", value=True)
force_recompute = st.checkbox("Force recompute (ignore cache)", value=False)

book_root = resolver.book_dir(output_root, book)
run_ids = [run.get("run_id") for run in runs if run.get("run_id")]
quality_report, cache_hit = load_or_compute_book_report(
    book_root,
    [run_id for run_id in run_ids if isinstance(run_id, str)],
    limit=int(limit),
    sample_mode=sample_mode,
    seed=int(seed),
    max_bytes_mb=int(max_bytes),
    cache=use_cache,
    force=force_recompute,
)

cache_info = quality_report.get("cache") if isinstance(quality_report, dict) else {}
cache_created = cache_info.get("created_at") if isinstance(cache_info, dict) else None
cache_key = cache_info.get("key") if isinstance(cache_info, dict) else None
cache_label = "cache hit" if cache_hit else "cache miss"
st.caption(f"{cache_label}")
if cache_created or cache_key:
    with st.expander("Cache details", expanded=False):
        st.write({"created_at": cache_created, "key": cache_key})

sampling = quality_report.get("sampling") if isinstance(quality_report, dict) else {}
sampling_artifacts = sampling.get("artifacts") if isinstance(sampling, dict) else {}
sampled_any = any(
    isinstance(entry, dict) and entry.get("sampled") for entry in sampling_artifacts.values()
)
if sampled_any:
    st.warning(
        f"SAMPLED (limit={sampling.get('limit')}, mode={sampling.get('mode')}, seed={sampling.get('seed')})"
    )
    with st.expander("Sampling details", expanded=False):
        st.write(sampling)

quality_map = {
    entry.get("run_id"): entry
    for entry in (quality_report.get("runs") if isinstance(quality_report, dict) else [])
    if isinstance(entry, dict)
}

rows: List[Dict[str, Any]] = []
error_counts: Dict[str, int] = {}

for run in runs:
    run_id = run.get("run_id")
    if not run_id:
        continue
    quality = quality_map.get(run_id, {})
    metrics = quality.get("metrics") if isinstance(quality, dict) else {}
    metrics = metrics if isinstance(metrics, dict) else {}

    rows.append(
        {
            "run_id": run_id,
            "status": quality.get("status") or run.get("status"),
            "pipeline_version": quality.get("pipeline_version") or run.get("pipeline_version"),
            "started_at": formatters.format_iso(run.get("start_time") or run.get("started_at")),
            "started_at_ts": run.get("_started_at_ts") or 0,
            "score": quality.get("score"),
            "low_confidence_rate": metrics.get("low_confidence_rate"),
            "warnings": metrics.get("warnings_count"),
            "errors": metrics.get("errors_count"),
        }
    )

    for err in run.get("errors") if isinstance(run.get("errors"), list) else []:
        err_type = err.get("type") or "unknown"
        error_counts[err_type] = error_counts.get(err_type, 0) + 1

df = pd.DataFrame(rows)
df_sorted = df.sort_values("started_at_ts") if not df.empty else df

st.markdown("### Scores")
if df.empty:
    st.info("No quality data available.")
else:
    score_chart = df_sorted.set_index("started_at")["score"]
    st.line_chart(score_chart)

    low_conf_chart = df_sorted.set_index("started_at")["low_confidence_rate"]
    st.line_chart(low_conf_chart)

    st.markdown("### Run list")
    st.dataframe(
        df.drop(columns=["started_at_ts"]),
        hide_index=True,
        use_container_width=True,
    )

st.markdown("### Error taxonomy")
if error_counts:
    error_df = pd.DataFrame(
        [{"type": key, "count": value} for key, value in sorted(error_counts.items())]
    )
    st.bar_chart(error_df.set_index("type"))
else:
    st.info("No errors recorded for these runs.")
