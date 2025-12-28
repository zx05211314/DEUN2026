from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

import pandas as pd
import streamlit as st

from app import telemetry
from app.mode import require_dev


OUTPUT_ROOT = Path("output")


def _parse_ts(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except Exception:
        return None


def _in_date_range(ts: Optional[datetime], start: Optional[date], end: Optional[date]) -> bool:
    if ts is None:
        return False
    ts_date = ts.date()
    if start and ts_date < start:
        return False
    if end and ts_date > end:
        return False
    return True


@st.cache_data(show_spinner=False)
def _load_data() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = telemetry.load_aggregates(OUTPUT_ROOT)
    events = data.get("events") or []
    feedback = data.get("feedback") or []
    return events, feedback


st.set_page_config(page_title="回饋統計", layout="wide")
require_dev()

st.title("回饋統計")
st.caption("資料僅儲存在本機 output 資料夾，不會上傳或分享。")

events, feedback = _load_data()

if not events and not feedback:
    st.info("尚未啟用本機回饋或目前沒有任何紀錄。")
    st.stop()

st.markdown("### 篩選")
filter_cols = st.columns([2, 2, 2])
book_query = filter_cols[0].text_input("書名包含", value="", key="fb_book_query")
rating_threshold = filter_cols[1].slider("僅顯示整體評分 ≤", 1, 5, 5, key="fb_rating_threshold")
use_date = filter_cols[2].checkbox("啟用日期範圍", value=False, key="fb_use_date")

start_date = None
end_date = None
if use_date:
    today = date.today()
    default_start = today - timedelta(days=30)
    date_range = st.date_input("日期範圍", value=(default_start, today), key="fb_date_range")
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_date, end_date = date_range

def _book_match(value: str) -> bool:
    if not book_query:
        return True
    return book_query.lower() in (value or "").lower()


filtered_events = []
for event in events:
    if not _book_match(str(event.get("book") or "")):
        continue
    ts = _parse_ts(event.get("ts"))
    if use_date and not _in_date_range(ts, start_date, end_date):
        continue
    filtered_events.append(event)

filtered_feedback = []
for entry in feedback:
    if not _book_match(str(entry.get("book") or "")):
        continue
    ts = _parse_ts(entry.get("ts"))
    if use_date and not _in_date_range(ts, start_date, end_date):
        continue
    overall = entry.get("ratings", {}).get("overall_usefulness")
    if isinstance(overall, int) and overall > rating_threshold:
        continue
    filtered_feedback.append(entry)

run_started = [e for e in filtered_events if e.get("event") == "run_started"]
run_completed = [e for e in filtered_events if e.get("event") == "run_completed"]
run_failed = [e for e in filtered_events if e.get("event") == "run_failed"]

total_runs = len(run_started)
completed_runs = len(run_completed)
completion_rate = (completed_runs / total_runs * 100) if total_runs else 0.0

missing_counts: Counter[str] = Counter()
for event in run_completed:
    outputs = (event.get("meta") or {}).get("outputs") or {}
    for key, present in outputs.items():
        if present is False:
            missing_counts[str(key)] += 1

most_missing = missing_counts.most_common(1)
missing_label = f"{most_missing[0][0]} ({most_missing[0][1]})" if most_missing else "無"

def _avg_rating(key: str) -> str:
    values = []
    for entry in filtered_feedback:
        rating = entry.get("ratings", {}).get(key)
        if isinstance(rating, int):
            values.append(rating)
    if not values:
        return "-"
    return f"{sum(values) / len(values):.2f}"


issue_counts: Counter[str] = Counter()
for entry in filtered_feedback:
    issues = entry.get("issues") or {}
    if not isinstance(issues, dict):
        continue
    for key, flagged in issues.items():
        if flagged:
            issue_counts[str(key)] += 1
most_issue = issue_counts.most_common(1)
issue_label = f"{most_issue[0][0]} ({most_issue[0][1]})" if most_issue else "無"

summary_cols = st.columns(4)
summary_cols[0].metric("總啟動次數", total_runs)
summary_cols[1].metric("完成率", f"{completion_rate:.1f}%")
summary_cols[2].metric("最常缺少輸出", missing_label)
summary_cols[3].metric("最常回饋問題", issue_label)

rating_cols = st.columns(4)
rating_cols[0].metric("整體有用程度", _avg_rating("overall_usefulness"))
rating_cols[1].metric("角色區", _avg_rating("character_section"))
rating_cols[2].metric("關係區", _avg_rating("relationship_section"))
rating_cols[3].metric("時間線區", _avg_rating("timeline_section"))

event_counts = Counter(str(e.get("event") or "unknown") for e in filtered_events)
if event_counts:
    st.markdown("### 使用行為統計")
    event_df = pd.DataFrame(
        [{"event": event, "count": count} for event, count in event_counts.most_common()]
    )
    st.dataframe(event_df, hide_index=True, use_container_width=True)

st.markdown("### 最近回饋")
rows = []
for entry in filtered_feedback:
    ratings = entry.get("ratings", {}) if isinstance(entry.get("ratings"), dict) else {}
    issues = entry.get("issues", {}) if isinstance(entry.get("issues"), dict) else {}
    issue_list = [name for name, flagged in issues.items() if flagged]
    comment = entry.get("comment") or ""
    if len(str(comment)) > 300:
        comment = str(comment)[:297] + "..."
    rows.append(
        {
            "時間": entry.get("ts") or "-",
            "書名": entry.get("book") or "-",
            "整體": ratings.get("overall_usefulness"),
            "角色": ratings.get("character_section"),
            "關係": ratings.get("relationship_section"),
            "時間線": ratings.get("timeline_section"),
            "信心感受": entry.get("confidence_user_feel") or "-",
            "問題": ", ".join(issue_list) if issue_list else "-",
            "留言": comment,
        }
    )

if rows:
    rows.sort(key=lambda x: x.get("時間") or "", reverse=True)
    st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
else:
    st.info("符合條件的回饋資料為 0 筆。")

st.markdown("### 匯出")
summary_payload = {
    "total_runs": total_runs,
    "completed_runs": completed_runs,
    "completion_rate": round(completion_rate, 2),
    "most_missing_output": missing_label,
    "most_common_issue": issue_label,
    "average_ratings": {
        "overall_usefulness": _avg_rating("overall_usefulness"),
        "character_section": _avg_rating("character_section"),
        "relationship_section": _avg_rating("relationship_section"),
        "timeline_section": _avg_rating("timeline_section"),
    },
    "event_counts": dict(event_counts),
}

st.download_button(
    "下載統計摘要（JSON）",
    data=json.dumps(summary_payload, ensure_ascii=False, indent=2).encode("utf-8"),
    file_name="telemetry_summary.json",
    mime="application/json",
)

if rows:
    feedback_df = pd.DataFrame(rows)
    st.download_button(
        "下載回饋明細（CSV）",
        data=feedback_df.to_csv(index=False).encode("utf-8"),
        file_name="feedback_entries.csv",
        mime="text/csv",
    )
