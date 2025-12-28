from __future__ import annotations

import re

_RUN_ID_ALLOWED_RE = re.compile(r"[^A-Za-z0-9_-]+")


def sanitize_run_id(raw: str | None) -> str:
    if not raw:
        return ""
    cleaned = _RUN_ID_ALLOWED_RE.sub("_", str(raw))
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if len(cleaned) > 64:
        cleaned = cleaned[:64]
    return cleaned
