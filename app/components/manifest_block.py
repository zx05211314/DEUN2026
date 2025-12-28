from __future__ import annotations

from typing import Optional

import streamlit as st

from app.utils.ui_context import UIContext, MANIFEST_MODE_BLOCKED


def render_manifest_blocked(context: UIContext, *, page_label: str) -> bool:
    if context.manifest_health not in {"Missing", "Corrupt"}:
        return False

    run_id = context.chosen_run_id or "-"
    reason = context.manifest_health_reason or "unknown"
    manifest_path = context.manifest_paths.get("run_manifest")
    manifest_label = str(manifest_path) if manifest_path else "-"
    reason_line = f"Manifest health: {context.manifest_health} ({reason})"
    lines = [
        f"{page_label} blocked by manifest health.",
        reason_line,
        f"Run id: {run_id}",
        f"Manifest: {manifest_label}",
        f"Mode: {MANIFEST_MODE_BLOCKED}",
        "Fix actions:",
        "- Rerun the pipeline for this run (or delete the run and rerun).",
        "- Select another run.",
        "- If the run is still in progress, wait for completion.",
    ]
    st.error("\n".join(lines))
    return True
