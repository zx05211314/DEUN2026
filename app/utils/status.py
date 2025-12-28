from __future__ import annotations

from typing import Any

SUCCESS_LIKE = {
    "success",
    "succeeded",
    "completed",
    "partial",
    "done",
}


def _extract_status(value: Any) -> str:
    if isinstance(value, dict):
        status = value.get("status") or value.get("state") or value.get("result")
        if status is None:
            code = value.get("exit_code") or value.get("return_code")
            if code is not None:
                try:
                    return "success" if int(code) == 0 else "failed"
                except Exception:
                    return ""
        return str(status or "").strip().lower()
    return str(value or "").strip().lower()


def is_success_like(value: Any) -> bool:
    status = _extract_status(value)
    return status in SUCCESS_LIKE
