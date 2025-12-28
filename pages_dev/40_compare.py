from __future__ import annotations

import json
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
from scripts.compare_runs import load_or_compute_compare


st.set_page_config(page_title="結果比較（Compare Runs）", layout="wide")
require_dev()
settings = formatters.ensure_settings()
output_root = Path(settings["output_root"])

st.title("結果比較（Compare Runs）")


def _safe_read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=True, sort_keys=True)
    return value


def _flatten_components(payload: Dict[str, Any], prefix: str = "") -> Dict[str, Any]:
    flat: Dict[str, Any] = {}
    for key, value in payload.items():
        if key is None:
            continue
        label = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(_flatten_components(value, prefix=label))
        else:
            flat[label] = _normalize_value(value)
    return flat


def _load_components(book_root: Path, run_id: str) -> tuple[Dict[str, Any], str]:
    manifest = _safe_read_json(resolver.run_manifest_path(book_root, run_id))
    components = manifest.get("inputs_fingerprint_components") if isinstance(manifest, dict) else None
    if isinstance(components, dict) and components:
        return components, "run_manifest"

    metadata = _safe_read_json(resolver.run_metadata_path(book_root, run_id))
    components = metadata.get("inputs_fingerprint_components") if isinstance(metadata, dict) else None
    if isinstance(components, dict) and components:
        return components, "run_metadata"

    return {}, "missing"


def _render_components_diff(book_root: Path, run_a: str, run_b: str) -> None:
    components_a, source_a = _load_components(book_root, run_a)
    components_b, source_b = _load_components(book_root, run_b)

    if not components_a and not components_b:
        st.info("No inputs_fingerprint_components found for either run.")
        return

    st.caption(f"Components source: A={source_a}, B={source_b}")
    flat_a = _flatten_components(components_a)
    flat_b = _flatten_components(components_b)
    keys = sorted(set(flat_a.keys()) | set(flat_b.keys()))

    rows: List[Dict[str, Any]] = []
    same = 0
    only_a = 0
    only_b = 0
    changed = 0
    for key in keys:
        val_a = flat_a.get(key)
        val_b = flat_b.get(key)
        if key in flat_a and key not in flat_b:
            status = "only_a"
            only_a += 1
        elif key not in flat_a and key in flat_b:
            status = "only_b"
            only_b += 1
        else:
            status = "same" if val_a == val_b else "diff"
            if status == "same":
                same += 1
            else:
                changed += 1
        rows.append({"key": key, "run_a": val_a, "run_b": val_b, "status": status})

    summary_cols = st.columns(4)
    summary_cols[0].metric("Same", same)
    summary_cols[1].metric("Different", changed)
    summary_cols[2].metric("Only in A", only_a)
    summary_cols[3].metric("Only in B", only_b)
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)


def _manifest_health(path: Path) -> tuple[str, str]:
    if not path.exists():
        return "Missing", "missing_file"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return "Corrupt", "unreadable_json"
    if not isinstance(data, dict) or not data:
        return "Corrupt", "invalid_manifest_content"
    return "Healthy", ""


def _render_compare_block(run_id: str, health: str, reason: str, path: Path) -> None:
    lines = [
        "Compare blocked by manifest health.",
        f"Run id: {run_id}",
        f"Manifest health: {health} ({reason})",
        f"Manifest: {path}",
        "Fix actions:",
        "- Rerun the pipeline for this run (or delete the run and rerun).",
        "- Select another run.",
        "- If the run is still in progress, wait for completion.",
    ]
    st.error("\n".join(lines))

books = [p.name for p in fs.iterdir(output_root) if fs.is_dir(p)]
book = st.selectbox("Book", options=[""] + sorted(books))
if not book:
    st.info("Select a book to compare runs.")
    st.stop()

book_root = resolver.book_dir(output_root, book)
summary = _safe_read_json(resolver.metadata_summary_path(book_root))
summary_runs = summary.get("runs") if isinstance(summary.get("runs"), list) else []

runs = run_manifest.list_job_manifests(output_root, book_query=book, limit=0)
runs = [run for run in runs if run.get("book") == book]
manifest_map: Dict[str, Dict[str, Any]] = {run.get("run_id"): run for run in runs if run.get("run_id")}

run_map: Dict[str, Dict[str, Any]] = {}
run_ids: List[str] = []
if summary_runs:
    for run in summary_runs:
        if not isinstance(run, dict):
            continue
        run_id = run.get("run_id")
        if not run_id:
            continue
        merged = dict(manifest_map.get(run_id, {}))
        merged.update(run)
        run_map[str(run_id)] = merged
        run_ids.append(str(run_id))
else:
    run_map = dict(manifest_map)
    run_ids = list(run_map.keys())

if not run_ids:
    st.info("No runs found for this book.")
    st.stop()

def _label(run_id: str) -> str:
    run = run_map.get(run_id, {})
    started = formatters.format_iso(run.get("start_time") or run.get("started_at"))
    status = run.get("status") or "unknown"
    version = run.get("pipeline_version") or "-"
    return f"{run_id} | {started} | {status} | {version}"

col1, col2 = st.columns(2)
run_a = col1.selectbox("Run A", options=run_ids, format_func=_label)
run_b = col2.selectbox("Run B", options=run_ids, index=min(1, len(run_ids) - 1), format_func=_label)
by_chapter = st.checkbox("Compare timeline by chapter", value=False)

manifest_a = resolver.run_manifest_path(book_root, run_a)
manifest_b = resolver.run_manifest_path(book_root, run_b)
health_a, reason_a = _manifest_health(manifest_a)
health_b, reason_b = _manifest_health(manifest_b)
if health_a in {"Missing", "Corrupt"}:
    _render_compare_block(run_a, health_a, reason_a, manifest_a)
    st.stop()
if health_b in {"Missing", "Corrupt"}:
    _render_compare_block(run_b, health_b, reason_b, manifest_b)
    st.stop()

st.markdown("### Run Inspector (inputs fingerprint components)")
_render_components_diff(book_root, run_a, run_b)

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

compare = st.button("Compare runs")
if not compare:
    st.stop()

report, cache_path, cache_hit = load_or_compute_compare(
    book_root,
    run_a,
    run_b,
    by_chapter=by_chapter,
    limit=int(limit),
    sample_mode=sample_mode,
    seed=int(seed),
    max_bytes_mb=int(max_bytes),
    cache=use_cache,
    force=force_recompute,
)

cache_info = report.get("cache") if isinstance(report, dict) else {}
cache_created = cache_info.get("created_at") if isinstance(cache_info, dict) else None
cache_key = cache_info.get("key") if isinstance(cache_info, dict) else None
cache_label = "cache hit" if cache_hit else "cache miss"
st.caption(f"{cache_label} | Report: {cache_path}")
if cache_created or cache_key:
    with st.expander("Cache details", expanded=False):
        st.write({"created_at": cache_created, "key": cache_key})

sampling = report.get("sampling") if isinstance(report, dict) else {}
sampling_artifacts = sampling.get("artifacts") if isinstance(sampling, dict) else {}
sampled_any = any(
    isinstance(entry, dict) and entry.get("sampled") for entry in sampling_artifacts.values()
)
if sampled_any:
    st.warning(f"SAMPLED (limit={sampling.get('limit')}, mode={sampling.get('mode')}, seed={sampling.get('seed')})")
    notes = report.get("notes") if isinstance(report, dict) else []
    if notes:
        st.caption("Notes: " + ", ".join(str(note) for note in notes))
    with st.expander("Sampling details", expanded=False):
        st.write(sampling)

summary = report.get("summary") or {}
timeline = summary.get("timeline") or {}
semantic = summary.get("semantic_relations") or {}

timeline_sampled = bool(isinstance(timeline, dict) and timeline.get("sampled"))
semantic_sampled = bool(isinstance(semantic, dict) and semantic.get("sampled"))

metrics_cols = st.columns(3)
metrics_cols[0].metric("Timeline delta (sampled)" if timeline_sampled else "Timeline delta", timeline.get("delta"))
metrics_cols[1].metric("Semantic delta (sampled)" if semantic_sampled else "Semantic delta", semantic.get("delta"))
metrics_cols[2].metric("Jaccard (sampled)" if semantic_sampled else "Jaccard", semantic.get("jaccard"))

st.markdown("### Summary")
st.json(summary)

params_diff = report.get("params_diff") or {}
if params_diff:
    rows = [{"param": k, "run_a": v[0], "run_b": v[1]} for k, v in params_diff.items()]
    st.markdown("### Params diff")
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
else:
    st.markdown("### Params diff")
    st.info("No param differences detected.")

by_chapter_rows: List[Dict[str, Any]] = report.get("by_chapter") or []
st.markdown("### By chapter")
if by_chapter_rows:
    st.dataframe(pd.DataFrame(by_chapter_rows), hide_index=True, use_container_width=True)
else:
    st.info("No chapter-level data available.")
