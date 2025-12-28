from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import streamlit as st

from app.mode import require_dev
from app.utils import resolver
from app.utils import user_lists
from app.utils.data_loaders import sanitize_book_name


OUTPUT_ROOT = Path("output")


def _parse_lines(text: str) -> list[str]:
    if not text:
        return []
    lines = [line.strip() for line in text.replace(",", "\n").splitlines() if line.strip()]
    seen = set()
    cleaned: list[str] = []
    for line in lines:
        if line in seen:
            continue
        cleaned.append(line)
        seen.add(line)
    return cleaned


def _parse_aliases(text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        left, right = line.split("=", 1)
        left = left.strip()
        right = right.strip()
        if left and right:
            mapping[left] = right
    return mapping


def _render_list_editor(prefix: str, data: dict[str, Any]) -> dict[str, Any]:
    edited: dict[str, Any] = {}
    edited["characters"] = _parse_lines(
        st.text_area("角色", value="\n".join(data.get("characters") or []), key=f"{prefix}_characters")
    )
    edited["items"] = _parse_lines(
        st.text_area("物件", value="\n".join(data.get("items") or []), key=f"{prefix}_items")
    )
    edited["places"] = _parse_lines(
        st.text_area("地點", value="\n".join(data.get("places") or []), key=f"{prefix}_places")
    )
    edited["orgs"] = _parse_lines(
        st.text_area("組織", value="\n".join(data.get("orgs") or []), key=f"{prefix}_orgs")
    )
    edited["timeline"] = _parse_lines(
        st.text_area("時間詞", value="\n".join(data.get("timeline") or []), key=f"{prefix}_timeline")
    )
    edited["include_events"] = _parse_lines(
        st.text_area(
            "保留事件 (include_events)",
            value="\n".join(data.get("include_events") or []),
            key=f"{prefix}_include_events",
        )
    )
    edited["exclude_events"] = _parse_lines(
        st.text_area(
            "排除事件 (exclude_events)",
            value="\n".join(data.get("exclude_events") or []),
            key=f"{prefix}_exclude_events",
        )
    )
    aliases_text = "\n".join(
        [f"{k}={v}" for k, v in (data.get("aliases") or {}).items()]
    )
    edited["aliases"] = _parse_aliases(
        st.text_area("別名 (alias=canonical)", value=aliases_text, key=f"{prefix}_aliases")
    )
    edited["notes"] = _parse_lines(
        st.text_area("備註", value="\n".join(data.get("notes") or []), key=f"{prefix}_notes")
    )
    return edited


st.set_page_config(page_title="名單管理", layout="wide")
require_dev()
st.title("名單管理")
st.caption("針對單一小說維護白名單 / 黑名單，並提供匯入匯出。")

books = sorted([p.name for p in OUTPUT_ROOT.iterdir() if p.is_dir() and not p.name.startswith("_")])
query_book = None
if hasattr(st, "query_params"):
    query_book = st.query_params.get("book")
else:
    query_book = st.experimental_get_query_params().get("book", [None])[0]

default_book = sanitize_book_name(str(query_book)) if query_book else ""
selected = st.selectbox("選擇書名", options=[""] + books, index=(books.index(default_book) + 1) if default_book in books else 0)
if not selected:
    st.info("請先選擇書名。")
    st.stop()

book_dir = resolver.book_dir(OUTPUT_ROOT, selected)
whitelist_path, blacklist_path = user_lists.list_paths(book_dir)
whitelist = user_lists.load_list(whitelist_path)
blacklist = user_lists.load_list(blacklist_path)
if not whitelist_path.exists():
    user_lists.save_list(whitelist_path, whitelist)
if not blacklist_path.exists():
    user_lists.save_list(blacklist_path, blacklist)

tabs = st.tabs(["白名單", "黑名單"])
with tabs[0]:
    st.caption(f"檔案：{whitelist_path}")
    upload = st.file_uploader("匯入白名單 JSON", type=["json"], key="import_whitelist")
    if upload:
        try:
            payload = json.loads(upload.getvalue().decode("utf-8"))
            whitelist = user_lists.normalize_list_data(payload)
            st.success("已載入匯入內容。")
        except Exception as exc:
            st.error(f"匯入失敗：{exc}")
    edited = _render_list_editor("wl", whitelist)
    if st.button("儲存白名單", key="save_whitelist"):
        user_lists.save_list(whitelist_path, edited)
        st.success("已儲存白名單。")
    st.download_button(
        "匯出白名單 JSON",
        data=json.dumps(whitelist, ensure_ascii=False, indent=2),
        file_name="whitelist.json",
        mime="application/json",
    )

with tabs[1]:
    st.caption(f"檔案：{blacklist_path}")
    upload = st.file_uploader("匯入黑名單 JSON", type=["json"], key="import_blacklist")
    if upload:
        try:
            payload = json.loads(upload.getvalue().decode("utf-8"))
            blacklist = user_lists.normalize_list_data(payload)
            st.success("已載入匯入內容。")
        except Exception as exc:
            st.error(f"匯入失敗：{exc}")
    edited = _render_list_editor("bl", blacklist)
    if st.button("儲存黑名單", key="save_blacklist"):
        user_lists.save_list(blacklist_path, edited)
        st.success("已儲存黑名單。")
    st.download_button(
        "匯出黑名單 JSON",
        data=json.dumps(blacklist, ensure_ascii=False, indent=2),
        file_name="blacklist.json",
        mime="application/json",
    )
