from __future__ import annotations

import pandas as pd
import streamlit as st

from app.mode import render_mode_switcher

from app.components.run_header import render_run_header
from app.utils import fs
from app.utils.data_loaders import load_outputs, sanitize_book_name, validate_novel_input
from app.utils.ui_context import load_ui_context


def main():
    render_mode_switcher()
    st.set_page_config(page_title="章節摘要", layout="wide")
    st.title("章節摘要")
    st.caption("此頁僅呈現章節層級摘要，請先於主頁跑完 pipeline 後再瀏覽。")

    book_name_input = st.text_input("?? (output/<book_name>/)", value="")
    sanitized_book_name = sanitize_book_name(book_name_input)

    if not sanitized_book_name:
        st.info("??????")
        return

    context = load_ui_context(sanitized_book_name)
    output_dir = context.book_root
    try:
        outputs = load_outputs(output_dir)
    except FileNotFoundError as exc:
        render_run_header(context)
        st.error(str(exc))
        return
    metadata = outputs.get("metadata", {})
    timeline = outputs.get("timeline", [])

    render_run_header(context)
    st.subheader("Metadata")
    st.json(metadata)
    st.json(metadata)

    st.subheader("Timeline (head)")
    if timeline:
        st.dataframe(pd.DataFrame(timeline).head(50), width="stretch")
    else:
        st.info("沒有 timeline 資料。")


if __name__ == "__main__":
    main()
