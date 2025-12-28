from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from app.utils.normalize import render_quality_tag


def _format_confidence(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"{float(value):.2f}"
    return ""


def render_detail_panel(selected_item: Dict[str, Any]) -> None:
    """統一顯示詳情卡片（事件或節點）。"""
    if not selected_item:
        return
    with st.expander("詳細資訊", expanded=True):
        if selected_item.get("type") == "node":
            st.markdown(f"**節點：{selected_item.get('name','')}**")
            if selected_item.get("degree") is not None:
                st.caption(f"度數：{selected_item['degree']}")
            rels = selected_item.get("related_relations") or []
            st.markdown(f"關聯語意筆數：{len(rels)}")
            if rels:
                df = pd.DataFrame(rels)
                st.dataframe(df, width="stretch")
        else:
            st.markdown(f"sentence: {selected_item.get('sentence','')}")
            st.markdown(
                f"speaker: {selected_item.get('speaker','')} | voice: {selected_item.get('voice','')} | perspective: {selected_item.get('emotion_perspective','')}"
            )
            confidence = selected_item.get("confidence")
            low_confidence = selected_item.get("low_confidence")
            quality_tag = selected_item.get("quality_tag") or render_quality_tag(confidence, low_confidence)
            conf_display = _format_confidence(confidence) or "UNKNOWN"
            st.markdown(f"confidence: {conf_display} | quality: {quality_tag}")
            if quality_tag == "LOW":
                st.warning("⚠ 低信度：可能需人工校對")
            if selected_item.get("time"):
                st.caption(f"時間：{selected_item.get('time')}")


def render_tables(sem_filtered: List[Dict]) -> None:
    st.subheader("語意關聯表")
    if not sem_filtered:
        st.info("目前沒有可用的語意關聯資料。")
        return
    df = pd.DataFrame(sem_filtered)
    if "quality_tag" not in df.columns:
        df["quality_tag"] = df.apply(
            lambda row: render_quality_tag(row.get("confidence"), row.get("low_confidence")),
            axis=1,
        )
    if "confidence" not in df.columns:
        df["confidence"] = ""
    else:
        df["confidence"] = df["confidence"].apply(_format_confidence)
    st.dataframe(df, width="stretch")
