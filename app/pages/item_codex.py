from __future__ import annotations

import pandas as pd
import streamlit as st

from app.mode import render_mode_switcher
from app.components.run_header import render_run_header
from app.utils import fs
from app.utils.data_loaders import load_outputs, sanitize_book_name
from app.utils.ui_context import load_ui_context


def main():
    render_mode_switcher()
    st.set_page_config(page_title="道具圖鑑", layout="wide")
    st.title("道具圖鑑")
    st.caption("展示 items.json 與 character_relations.json（若存在）。")

    book_name_input = st.text_input("書名 (output/<book_name>/)", value="")
    sanitized_book_name = sanitize_book_name(book_name_input)
    if not sanitized_book_name:
        st.info("請輸入書名。")
        return

    context = load_ui_context(sanitized_book_name)
    output_dir = context.book_root
    if not fs.exists(output_dir):
        st.warning(f"????????{output_dir}")
        return

    try:
        outputs = load_outputs(output_dir)
    except FileNotFoundError as exc:
        render_run_header(context)
        st.error(str(exc))
        return
    render_run_header(context)

    st.subheader("Items")
    items = outputs.get("items", [])
    if items:
        st.dataframe(pd.DataFrame(items), width="stretch")
    else:
        st.info("沒有 items 資料。")

    st.subheader("Character Relations")
    char_rel = outputs.get("character_relations", [])
    if char_rel:
        st.dataframe(pd.DataFrame(char_rel), width="stretch")
    else:
        st.info("沒有 character_relations 資料。")


if __name__ == "__main__":
    main()
