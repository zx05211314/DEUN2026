from __future__ import annotations

from typing import Any, Iterable, List, Set, Tuple

import streamlit as st

from app.utils.ui_context import UIContext


def _entry_key(item: Any) -> Tuple[str, str]:
    if isinstance(item, dict):
        code = (
            item.get("warning_code")
            or item.get("error_code")
            or item.get("code")
            or item.get("kind")
            or ""
        )
        message = item.get("message") or item.get("warning") or item.get("error") or str(item)
        return (str(code), str(message))
    return ("", str(item))


def _format_entries(items: Iterable[Any], *, max_items: int, seen: Set[Tuple[str, str]]) -> List[str]:
    rendered: List[str] = []
    for item in items:
        key = _entry_key(item)
        if key in seen:
            continue
        seen.add(key)
        if isinstance(item, dict):
            message = item.get("message") or item.get("warning") or item.get("error")
            rendered.append(str(message or item))
        else:
            rendered.append(str(item))
        if len(rendered) >= max_items:
            break
    return rendered


def _render_list(
    label: str,
    entries: Iterable[Any],
    *,
    max_items: int,
    level: str,
    seen: Set[Tuple[str, str]],
) -> None:
    items = _format_entries(entries, max_items=max_items, seen=seen)
    if not items:
        return
    body = "\n".join(f"- {item}" for item in items)
    if level == "error":
        st.error(f"{label}:\n{body}")
    else:
        st.warning(f"{label}:\n{body}")


def render_run_messages(context: UIContext, *, max_items: int = 5) -> None:
    seen: Set[Tuple[str, str]] = set()
    _render_list(
        "UI context errors",
        context.errors,
        max_items=max_items,
        level="error",
        seen=seen,
    )
    _render_list(
        "Run errors",
        context.run_errors,
        max_items=max_items,
        level="error",
        seen=seen,
    )
    _render_list(
        "Run warnings",
        context.run_warnings,
        max_items=max_items,
        level="warn",
        seen=seen,
    )
    _render_list(
        "UI context warnings",
        context.warnings,
        max_items=max_items,
        level="warn",
        seen=seen,
    )
