from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import streamlit as st

from app.utils import resolver


def _format_confidence(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except Exception:
        return "n/a"


def _format_resolve_warnings(warnings: list[str], limit: int = 3) -> str:
    if not warnings:
        return ""
    shown = warnings[:limit]
    remaining = len(warnings) - len(shown)
    text = ", ".join(shown)
    if remaining > 0:
        text = f"{text} (+{remaining} more)"
    return text


def render_resolve_banner(resolve: resolver.ResolveResult | None) -> None:
    if not resolve:
        return
    level, message = resolver.format_resolve_banner(resolve)
    selected_id = resolve.selected.run_id if resolve.selected else "-"
    warnings = _format_resolve_warnings(resolve.warnings or [])
    lines = [
        message,
        f"Mode: {resolve.mode}",
        f"Selected run: {selected_id}",
        f"Reason: {resolve.reason}",
    ]
    if warnings:
        lines.append(f"Warnings: {warnings}")
    content = "\n".join(lines)

    if level == "error":
        st.error(content)
    elif level == "warn":
        st.warning(content)
    elif level == "info":
        st.info(content)
    else:
        st.success(content)


def render_status_block(
    metadata: Dict[str, Any],
    resolve: resolver.ResolveResult | None = None,
    *,
    metadata_trusted: bool = True,
    missing_required: list[str] | None = None,
) -> None:
    render_resolve_banner(resolve)
    if not metadata:
        st.info("Run metadata not found.")
        return
    if not metadata_trusted:
        st.warning("Metadata is stale/untrusted; status fields may be outdated.")

    status = metadata.get("status", "unknown")
    pipeline_version = metadata.get("pipeline_version", "")
    contract_version = metadata.get("contract_version", "")
    normalization_version = metadata.get("normalization_version", "")
    run_id = metadata.get("run_id")
    if missing_required is None:
        missing_required = metadata.get("missing_required") or []
        if not metadata_trusted:
            missing_required = []
    threshold = metadata.get("low_confidence_threshold")
    artifacts = metadata.get("artifacts") or {}
    error_summary = metadata.get("error_summary") or []

    st.subheader("Status")
    st.markdown(f"**status**: {status}")
    if pipeline_version:
        st.caption(f"pipeline_version: {pipeline_version}")
    if contract_version:
        st.caption(f"contract_version: {contract_version}")
    if normalization_version:
        st.caption(f"normalization_version: {normalization_version}")
    if run_id:
        st.caption(f"run_id: {run_id}")
    applied_limits = metadata.get("applied_limits") if isinstance(metadata, dict) else {}
    if isinstance(applied_limits, dict) and applied_limits:
        st.caption(
            "applied_limits: "
            f"limit_chapters={applied_limits.get('limit_chapters')} "
            f"limit_sentences={applied_limits.get('limit_sentences')}"
        )
    if missing_required:
        st.warning(f"Missing required: {', '.join(missing_required)}")
    if isinstance(error_summary, list) and error_summary:
        rows = []
        for err in error_summary:
            if not isinstance(err, dict):
                continue
            rows.append(
                {
                    "type": err.get("type") or "unknown",
                    "stage": err.get("stage") or "-",
                    "message": err.get("message") or "",
                }
            )
        if rows:
            st.dataframe(rows, hide_index=True, use_container_width=True)
    if isinstance(artifacts, dict):
        artifact_rows = []
        for name, entry in artifacts.items():
            if not isinstance(entry, dict):
                continue
            artifact_rows.append(
                {
                    "artifact": name,
                    "exists": entry.get("exists"),
                    "path": entry.get("path"),
                }
            )
        if artifact_rows:
            artifact_rows.sort(key=lambda row: row["artifact"])
            st.dataframe(artifact_rows, hide_index=True, use_container_width=True)

    for key, label in (("semantic_relations", "semantic_relations"), ("timeline", "timeline")):
        entry = artifacts.get(key)
        if not isinstance(entry, dict) or not entry.get("exists"):
            continue
        conf = entry.get("confidence") or {}
        low_n = entry.get("low_confidence_n")
        stats_bits = []
        if isinstance(low_n, int):
            if threshold is None:
                stats_bits.append(f"low_confidence: {low_n}")
            else:
                stats_bits.append(f"low_confidence: {low_n} (<{threshold})")
        if isinstance(conf, dict):
            p50 = conf.get("p50")
            p90 = conf.get("p90")
            if p50 is not None:
                stats_bits.append(f"p50={_format_confidence(p50)}")
            if p90 is not None:
                stats_bits.append(f"p90={_format_confidence(p90)}")
        if stats_bits:
            st.caption(f"{label}: " + ", ".join(stats_bits))


def render_metadata(metadata: Dict[str, Any], output_dir: Path) -> None:
    if not metadata:
        st.info("Run metadata not found.")
        return
    st.subheader("Run metadata")
    book = metadata.get("book", "")
    run_id = metadata.get("run_id") or "-"
    status = metadata.get("status") or "unknown"
    pipeline_version = metadata.get("pipeline_version") or "-"
    contract_version = metadata.get("contract_version") or "-"
    normalization_version = metadata.get("normalization_version") or "-"
    applied_limits = metadata.get("applied_limits") if isinstance(metadata.get("applied_limits"), dict) else {}

    st.markdown(
        f"""
**Book**: {book}
**Run id**: {run_id}
**Status**: {status}
**Pipeline version**: {pipeline_version}
**Contract version**: {contract_version}
**Normalization version**: {normalization_version}
**Limits**: limit_chapters={applied_limits.get('limit_chapters')} / limit_sentences={applied_limits.get('limit_sentences')}
**Output dir**: {output_dir}
"""
    )
