from __future__ import annotations

import json
import streamlit as st

from app.mode import is_dev, strict_metadata_enabled
from app.utils import resolver
from app.utils.ui_context import (
    UIContext,
    MANIFEST_MODE_DEGRADED,
    get_artifact_status,
)
from app.components.run_messages import render_run_messages


def _render_banner(level: str, message: str) -> None:
    if level == "error":
        st.error(message)
    elif level == "warn":
        st.warning(message)
    elif level == "info":
        st.info(message)
    else:
        st.success(message)


def render_run_header(
    context: UIContext,
    *,
    title: str | None = None,
    show_missing_required: bool = True,
) -> None:
    if title:
        st.subheader(title)

    render_run_messages(context)
    _render_banner(context.banner_level, context.banner_message)

    if strict_metadata_enabled() and context.chosen_run_id and not context.metadata:
        st.error("Strict metadata mode: per-run metadata missing; rendering stopped.")
        st.stop()

    if is_dev():
        try:
            summary_path = resolver.metadata_summary_path(context.book_root)
            summary = {}
            if summary_path.exists():
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
            summary_latest = summary.get("latest_run_id") if isinstance(summary, dict) else None
        except Exception:
            summary_latest = None
        latest_file = resolver.get_latest_run_id(context.book_root)
        manifest_default = resolver.get_manifest_default_run_id(context.book_root)
        if summary_latest and latest_file and str(summary_latest) != str(latest_file):
            st.warning(
                "latest_run_id mismatch: metadata_summary.latest_run_id differs from latest_run_id.txt "
                f"(summary={summary_latest}, latest_file={latest_file}). Using summary."
            )
        if summary_latest and manifest_default and str(summary_latest) != str(manifest_default):
            st.warning(
                "latest_run_id mismatch: metadata_summary.latest_run_id differs from manifest default "
                f"(summary={summary_latest}, manifest_default={manifest_default}). Using summary."
            )

    if context.is_locked:
        active = context.lock_run_id or "-"
        st.warning(f"Pipeline is running (active run: {active}). Results may be stale.")

    health_label = f"Manifest health: {context.manifest_health}"
    if context.manifest_health_reason:
        health_label = f"{health_label} ({context.manifest_health_reason})"
    if context.manifest_health == "Healthy":
        st.caption(health_label)
    elif context.manifest_health == "Stale":
        st.info(health_label)
    elif context.manifest_health == "Missing":
        st.warning(health_label)
    elif context.manifest_health == "Corrupt":
        st.error(health_label)

    if not context.metadata_trusted:
        stale_run = context.metadata_run_id or "-"
        selected_run = context.chosen_run_id or "-"
        st.warning(
            "Metadata is stale/untrusted for this selection. "
            f"selected={selected_run} metadata={stale_run}. "
            "Rerun to refresh metadata or reselect the intended run."
        )

    run_manifest_path = context.manifest_paths.get("run_manifest")
    if context.chosen_run_id and (
        not run_manifest_path
        or not run_manifest_path.exists()
        or context.manifest_health == "Corrupt"
    ):
        st.info("Run manifest missing/unreadable; required/missing unavailable.")
        st.caption(f"Mode: {MANIFEST_MODE_DEGRADED}")

    if context.chosen_run_id:
        st.caption(f"Viewing run: {context.chosen_run_id}")
    if context.run_status:
        st.caption(f"Run status: {context.run_status}")
    if context.resolve:
        st.caption(f"Selection reason: {context.resolve.reason}")

    if context.is_locked and context.lock_run_id:
        st.caption(f"Active run: {context.lock_run_id}")

    applied_limits = {}
    if isinstance(context.run_manifest, dict):
        applied_limits = context.run_manifest.get("applied_limits") or {}
    if not applied_limits and context.metadata_trusted:
        applied_limits = context.metadata.get("applied_limits") or {}
    if isinstance(applied_limits, dict) and applied_limits:
        chapter_limit = applied_limits.get("limit_chapters")
        sentence_limit = applied_limits.get("limit_sentences")
        label = f"Applied limits: chapters={chapter_limit} sentences={sentence_limit}"
        if chapter_limit is not None or sentence_limit is not None:
            st.warning(f"{label} (truncated)")
        else:
            st.caption(label)

    if show_missing_required:
        if context.manifest_health in {"Missing", "Corrupt"}:
            st.caption("Required outputs unavailable; manifest missing/unreadable.")
        elif context.missing_required:
            details = []
            for name in context.missing_required:
                status = get_artifact_status(context, name)
                reason = status.get("missing_reason")
                if reason:
                    details.append(f"{name} ({reason})")
                else:
                    details.append(name)
            st.warning(f"Missing required outputs: {', '.join(details)}")
        elif context.required_artifacts:
            st.caption(
                f"Required outputs present: {len(context.present_required)}/{len(context.required_artifacts)}"
            )
