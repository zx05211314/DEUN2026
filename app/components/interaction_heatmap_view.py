from __future__ import annotations

from typing import Any, Dict, List

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from app.utils.causal_attribution import build_causal_attribution
from app.utils.consistency_checks import run_cross_view_checks
from app.utils.counterfactuals import simulate_confidence_shift, simulate_drop_entity
from app.utils.entity_registry import EntityRegistry
from app.utils.interaction import count_interactions
from app.utils.trace_index import TraceIndex


def render_interaction_heatmap(
    sem_filtered: List[Dict[str, Any]],
    registry: EntityRegistry | None = None,
) -> None:
    st.subheader("角色互動熱度矩陣")
    st.caption(
        "使用步驟：1) 選擇計數模式與信心下限；2) 觀察熱圖顏色（越暖＝互動次數越多）；"
        "3) 選擇互動組合查看事件列表；4) 展開 Causal attribution 檢視衍生貢獻與反事實模擬。"
    )

    if not sem_filtered:
        st.info("目前篩選條件下沒有任何語意關聯資料，無法計算角色互動。")
        return

    mode = st.radio(
        "計數模式",
        options=["binary", "occurrence"],
        format_func=lambda v: "單一事件計 1" if v == "binary" else "依事件內重複次數計算",
        horizontal=True,
    )
    min_confidence = st.slider("Minimum confidence", 0.0, 1.0, 0.0, 0.05)

    pair_counts, character_totals, diagnostics = count_interactions(
        sem_filtered, mode=mode, min_confidence=min_confidence, collect_traces=True
    )
    trace_index = TraceIndex.from_records(diagnostics.get("trace_records", []))

    if not pair_counts:
        st.info("目前角色數量過少，無法繪製互動熱度矩陣。請放寬篩選條件或選擇其他書目。")
        return

    total_interactions = int(sum(pair_counts.values()))
    distinct_pairs = len(pair_counts)
    characters = sorted(character_totals.keys())

    col1, col2, col3 = st.columns(3)
    col1.metric("總互動對數", distinct_pairs)
    col2.metric("總互動次數", total_interactions)
    col3.metric("角色數量", len(characters))

    with st.expander("計數規則", expanded=False):
        st.markdown(
            """
            * 互動單位：優先使用 event_id / sentence_id，否則以章節與序號或文本摘要組合產生固定 ID。
            * 配對方式：每個互動單位內的角色組合以無序配對計算（A-B 與 B-A 視為同一組）。
            * 預設模式："單一事件計 1" 代表同一事件內的重複只算一次。
            * "依事件內重複次數計算" 會依角色在同一事件內出現的次數取最小值累加。
            """
        )

    top_pairs = (
        pd.DataFrame(
            [
                {"角色 A": a, "角色 B": b, "互動次數": cnt}
                for (a, b), cnt in pair_counts.most_common()
            ]
        )
        .sort_values("互動次數", ascending=False)
        .head(20)
    )
    st.dataframe(top_pairs, width="stretch")

    slider_max = max(2, len(characters))
    top_n = st.slider("顯示前 N 位角色", min_value=2, max_value=slider_max, value=min(20, slider_max))

    sorted_chars = [c for c, _ in character_totals.most_common(top_n)]
    if len(sorted_chars) < 2:
        st.info("目前角色數量過少，無法繪製互動熱度矩陣。請放寬篩選條件或選擇其他書目。")
        return

    matrix = pd.DataFrame(0, index=sorted_chars, columns=sorted_chars)
    for (a, b), cnt in pair_counts.items():
        if a in matrix.index and b in matrix.columns:
            matrix.loc[a, b] = cnt
            matrix.loc[b, a] = cnt

    heatmap = go.Figure(
        data=[
            go.Heatmap(
                z=matrix.values,
                x=matrix.columns,
                y=matrix.index,
                colorscale="YlOrRd",
                colorbar=dict(title="互動次數", ticksuffix="×"),
            )
        ]
    )
    heatmap.update_layout(xaxis_title="角色", yaxis_title="角色")
    st.plotly_chart(heatmap, use_container_width=True)
    st.caption("提示：橘紅色越深代表互動次數越高；右側色階可協助判斷量級。")

    if st.checkbox("顯示診斷資訊"):
        diagnostics_block = {
            "計數模式": diagnostics.get("mode", mode),
            "互動單位數": diagnostics.get("units", 0),
            "語意列數": diagnostics.get("rows_total", len(sem_filtered)),
            "實際使用列數": diagnostics.get("rows_used", 0),
            "被捨棄（總計）": diagnostics.get("rows_dropped", 0),
            "被捨棄（無角色）": diagnostics.get("dropped", {}).get("no_participants", 0),
            "被捨棄（單一角色）": diagnostics.get("dropped", {}).get("single_participant", 0),
            "被捨棄（無 ID）": diagnostics.get("dropped", {}).get("invalid_unit", 0),
            "信心門檻": diagnostics.get("confidence_threshold", 0.0),
            "因信心過低被捨棄": diagnostics.get("dropped", {}).get("below_confidence", 0),
            "超過 5 位角色的事件": sum(
                1 for size in diagnostics.get("unit_participant_sizes", {}).values() if size > 5
            ),
            "含重複角色紀錄的事件": sum(
                1
                for dup in diagnostics.get("duplicate_role_mentions", {}).values()
                if dup
            ),
        }

        st.markdown("#### 診斷資訊")
        st.json(diagnostics_block)

        kept_buckets = diagnostics.get("confidence_buckets_kept")
        all_buckets = diagnostics.get("confidence_buckets_all")
        if all_buckets:
            st.markdown("信心分布")
            bucket_rows = []
            for bucket in sorted(all_buckets.keys()):
                bucket_rows.append(
                    {
                        "區間": bucket,
                        "總計": all_buckets[bucket],
                        "通過門檻": kept_buckets.get(bucket, 0) if kept_buckets else 0,
                    }
                )
            st.dataframe(pd.DataFrame(bucket_rows), width="stretch")

        drop_reasons = diagnostics.get("confidence_drop_reasons")
        if drop_reasons:
            st.markdown("被捨棄原因（前 10）")
            st.dataframe(
                pd.DataFrame(
                    [
                        {"訊息": reason, "次數": cnt}
                        for reason, cnt in drop_reasons.most_common(10)
                    ]
                ),
                width="stretch",
            )
        drop_summary = diagnostics.get("dropped", {})
        if drop_summary:
            st.markdown("捨棄摘要")
            st.dataframe(
                pd.DataFrame(
                    [
                        {"原因": k, "數量": v}
                        for k, v in sorted(drop_summary.items(), key=lambda kv: kv[0])
                    ]
                ),
                width="stretch",
            )

        if diagnostics.get("confidence_reasons"):
            st.markdown("信心調整訊息（前 10）")
            st.dataframe(
                pd.DataFrame(
                    [
                        {"訊息": reason, "次數": cnt}
                        for reason, cnt in diagnostics.get("confidence_reasons", {}).most_common(10)
                    ]
                ),
                width="stretch",
            )

        largest_units = sorted(
            diagnostics.get("unit_participant_sizes", {}).items(), key=lambda kv: kv[1], reverse=True
        )[:10]
        if largest_units:
            st.markdown("參與角色最多的事件（前 10 筆）")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "互動單位": unit_id,
                            "角色數": size,
                            "重複角色": ", ".join(
                                f"{role}×{cnt}"
                                for role, cnt in diagnostics.get("duplicate_role_mentions", {})
                                .get(unit_id, {})
                                .items()
                            ),
                        }
                        for unit_id, size in largest_units
                    ]
                ),
                width="stretch",
            )

        if pair_counts:
            pair_options = [f"{a} — {b}" for (a, b), _ in pair_counts.most_common(10)]
            selected_pair_label = (
                st.selectbox("選擇要檢視貢獻事件的互動組合", pair_options, index=0)
                if pair_options
                else None
            )
            selected_pair = None
            if selected_pair_label:
                parts = [p.strip() for p in selected_pair_label.split("—")]
                if len(parts) == 2:
                    selected_pair = tuple(sorted(parts))  # type: ignore[assignment]

            if selected_pair and selected_pair in diagnostics.get("pair_units", {}):
                pair_units = diagnostics["pair_units"][selected_pair]
                top_units = pair_units[:5]
                st.markdown("貢獻度最高的事件（前 5 筆）")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "互動單位": rec.unit_id,
                                "次數": rec.count,
                                "信心": f"{rec.final_confidence:.2f}",
                                "區間": rec.bucket,
                            }
                            for rec in top_units
                        ]
                    ),
                    width="stretch",
                )
                with st.expander("Causal attribution（衍生層，不影響計數）", expanded=False):
                    unit_labels = {
                        f"{rec.unit_id} | conf={rec.final_confidence:.2f} | cnt={rec.count}": rec
                        for rec in pair_units
                    }
                    selected_unit_label = st.selectbox(
                        "選擇要顯示貢獻圖的事件（衍生資訊，會自動保持權重合計＝1）",
                        options=list(unit_labels.keys()),
                        index=0 if unit_labels else None,
                    )
                    selected_unit = unit_labels.get(selected_unit_label) if selected_unit_label else None
                    if selected_unit:
                        attr = build_causal_attribution(selected_unit)
                        if attr.edges:
                            st.dataframe(
                                pd.DataFrame(
                                    [
                                        {
                                            "source_type": e.source_type,
                                            "source_id": e.source_id,
                                            "weight": round(e.weight, 4),
                                        }
                                        for e in attr.edges
                                    ]
                                ),
                                width="stretch",
                            )
                        else:
                            st.info("未擷取到貢獻邊，僅供顯示參考。")

                        if selected_unit.a or selected_unit.b:
                            st.markdown("**Counterfactuals（僅觀察，不改變計數：全部為衍生模擬）**")
                            if selected_unit.a:
                                drop_a = simulate_drop_entity(selected_unit, selected_unit.a)
                                st.write(
                                    {
                                        "drop": selected_unit.a,
                                        "verdict": drop_a.verdict,
                                        "after_edges": drop_a.delta["after_edges"],
                                    }
                                )
                            if selected_unit.b and selected_unit.b != selected_unit.a:
                                drop_b = simulate_drop_entity(selected_unit, selected_unit.b)
                                st.write(
                                    {
                                        "drop": selected_unit.b,
                                        "verdict": drop_b.verdict,
                                        "after_edges": drop_b.delta["after_edges"],
                                    }
                                )
                            st.caption("信心度微調僅用來觀察分桶變化，不會影響基礎計數或視圖。")
                            shift_delta = st.slider(
                                "信心度 counterfactual delta",
                                min_value=-0.5,
                                max_value=0.5,
                                value=0.0,
                                step=0.05,
                                key=f"cf_shift_{selected_unit.unit_id}",
                            )
                            if shift_delta != 0.0:
                                shift_res = simulate_confidence_shift(selected_unit, shift_delta)
                                st.write(
                                    {
                                        "delta": shift_delta,
                                        "verdict": shift_res.verdict,
                                        "before_bucket": shift_res.delta["before_bucket"],
                                        "after_bucket": shift_res.delta["after_bucket"],
                                    }
                                )

                        if trace_index.records:
                            related_traces = [
                                rec
                                for rec in trace_index.records
                                if rec.unit_id == selected_unit.unit_id
                                and trace_index._pair_from_metadata(rec) == selected_pair
                            ][:5]
                            if related_traces:
                                st.markdown("相關追蹤樣本（僅顯示前 5 筆）")
                                st.dataframe(
                                    pd.DataFrame(
                                        [
                                            {
                                                "trace_id": rec.trace_id,
                                                "信心": f"{rec.confidence:.2f}",
                                                "桶位": rec.confidence_bucket,
                                                "drop_reason": rec.drop_reason or "",
                                                "參與者": ", ".join(rec.source_metadata.get("participants", [])),
                                            }
                                            for rec in related_traces
                                        ]
                                    ),
                                    width="stretch",
                                )

            if trace_index.records:
                with st.expander("Explain / Trace (互動解釋)", expanded=False):
                    st.markdown(
                        f"信心門檻：{diagnostics.get('confidence_threshold', 0.0):.2f}，追蹤筆數：{len(trace_index.records)}"
                    )
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {"區間": bucket, "數量": cnt}
                                for bucket, cnt in sorted(trace_index.buckets().items())
                            ]
                        ),
                        width="stretch",
                    )

                    drop_summary = trace_index.drop_summary()
                    if drop_summary:
                        st.markdown("捨棄原因摘要")
                        st.dataframe(
                            pd.DataFrame(
                                [
                                    {"原因": reason, "數量": cnt}
                                    for reason, cnt in sorted(drop_summary.items(), key=lambda kv: kv[0])
                                ]
                            ),
                            width="stretch",
                        )

                    if selected_pair:
                        pair_summary = trace_index.summary_for_pair(selected_pair)
                        st.markdown(
                            f"互動組合 {selected_pair[0]} — {selected_pair[1]}：保留 {pair_summary['kept_records']} / 總計 {pair_summary['records']}"
                        )
                        if pair_summary["buckets"]:
                            st.dataframe(
                                pd.DataFrame(
                                    [
                                        {"區間": bucket, "保留數": cnt}
                                        for bucket, cnt in sorted(pair_summary["buckets"].items())
                                    ]
                                ),
                                width="stretch",
                            )
                        if pair_summary["drop_reasons"]:
                            st.dataframe(
                                pd.DataFrame(
                                    [
                                        {"捨棄原因": reason, "數量": cnt}
                                        for reason, cnt in sorted(pair_summary["drop_reasons"].items(), key=lambda kv: kv[0])
                                    ]
                                ),
                                width="stretch",
                            )

                        if pair_summary["top_entities"]:
                            st.markdown("參與角色頻率（保留紀錄）")
                            st.dataframe(
                                pd.DataFrame(
                                    [
                                        {"角色": ent, "次數": cnt}
                                        for ent, cnt in pair_summary["top_entities"]
                                    ]
                                ),
                                width="stretch",
                            )

                        sample_traces = pair_summary.get("sample_traces", [])
                        if sample_traces:
                            st.markdown("示例追蹤紀錄（最多 10 筆）")
                            st.dataframe(
                                pd.DataFrame(
                                    [
                                        {
                                            "trace_id": rec.trace_id,
                                            "unit_id": rec.unit_id,
                                            "信心": f"{rec.confidence:.2f}",
                                            "區間": rec.confidence_bucket,
                                            "捨棄原因": rec.drop_reason or "",
                                            "參與角色": ", ".join(
                                                rec.source_metadata.get("participants", [])
                                            ),
                                        }
                                        for rec in sample_traces
                                    ]
                                ),
                                width="stretch",
                            )

        with st.expander("Consistency", expanded=False):
            if st.checkbox("Run cross-view checks", value=False, key="consistency_run"):
                try:
                    thresholds = sorted({0.0, round(float(min_confidence), 2), 0.9})
                    report = run_cross_view_checks(
                        data_bundle={
                            "sem_filtered": sem_filtered,
                            "entity_registry": registry,
                        },
                        filters={"mode": mode},
                        thresholds=thresholds,
                        counting_modes=[mode],
                        trace_enabled=bool(trace_index.records),
                    )
                    st.write(
                        {
                            "ok": report.ok,
                            "passed": len(report.passed),
                            "failed": len(report.failed),
                            "summary": report.summary,
                        }
                    )
                    if report.failed:
                        st.dataframe(
                            pd.DataFrame(
                                [
                                    {
                                        "check": f.check_name,
                                        "metric": f.metric_key,
                                        "expected": f.expected,
                                        "actual": f.actual,
                                        "context": f.context,
                                        "trace_ids": ", ".join((f.trace_ids or [])[:5]),
                                    }
                                    for f in report.failed
                                ]
                            ),
                            width="stretch",
                        )
                    else:
                        st.success("Cross-view checks passed.")
                except Exception as exc:  # pragma: no cover - UI safety
                    st.warning(f"Consistency checks failed: {exc}")
