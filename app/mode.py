from __future__ import annotations

import os
from typing import Literal

import streamlit as st

Mode = Literal["user", "dev"]

USER_LABEL = "一般使用者"
DEV_LABEL = "開發者"
STRICT_METADATA_LABEL = "Strict metadata (block when missing)"


def _get_mode() -> Mode:
    mode = st.session_state.get("ui_mode")
    return "dev" if mode == "dev" else "user"


def render_mode_switcher() -> Mode:
    st.sidebar.markdown("### 模式")
    if "ui_mode" not in st.session_state:
        st.session_state["ui_mode"] = "user"

    labels = {"user": USER_LABEL, "dev": DEV_LABEL}
    selected = st.sidebar.radio(
        "模式切換",
        options=["user", "dev"],
        format_func=lambda value: labels.get(value, value),
        key="ui_mode",
    )

    if os.getenv("DEV_PIN"):
        if selected == "dev":
            st.sidebar.markdown("#### DEV PIN")
            pin = st.sidebar.text_input("輸入 PIN", type="password", key="dev_pin_input")
            if pin == os.getenv("DEV_PIN"):
                st.session_state["dev_pin_ok"] = True
            elif pin:
                st.session_state["dev_pin_ok"] = False
        else:
            st.session_state.pop("dev_pin_ok", None)

    if is_dev():
        st.sidebar.markdown("### Debug")
        st.sidebar.checkbox(STRICT_METADATA_LABEL, value=False, key="strict_metadata")

    return _get_mode()


def is_dev() -> bool:
    if _get_mode() != "dev":
        return False
    required = os.getenv("DEV_PIN")
    if required:
        return bool(st.session_state.get("dev_pin_ok"))
    return True


def require_dev() -> None:
    if not is_dev():
        st.error("此頁面僅供開發者模式使用。")
        st.stop()


def strict_metadata_enabled() -> bool:
    try:
        if not is_dev():
            return False
        return bool(st.session_state.get("strict_metadata"))
    except Exception:
        return False
