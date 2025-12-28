from __future__ import annotations

import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import streamlit as st

from app.components.progress_view import render_progress_panel
from app.components.run_header import render_run_header
from app.components.manifest_block import render_manifest_blocked
from app import share as share_utils
from app import telemetry
from app.jobs_ui import cli_actions, db_read, formatters
from app.utils import resolver
from app.utils import user_lists
from app.utils.data_loaders import sanitize_book_name
from app.utils.ui_context import load_ui_context, get_artifact_status


OUTPUT_ROOT = Path("output")
DB_PATH = Path(".jobs") / "deun_jobs.sqlite"


def _get_query_param(name: str) -> Optional[str]:
    if hasattr(st, "query_params"):
        value = st.query_params.get(name)
    else:
        value = st.experimental_get_query_params().get(name)
    if isinstance(value, list):
        return value[0] if value else None
    return value


@st.cache_data(show_spinner=False)
def _read_json_cached(path_str: str, mtime: float, cache_key: str) -> Any:
    try:
        return json.loads(Path(path_str).read_text(encoding="utf-8"))
    except Exception:
        return None


def _load_json(path: Optional[Path], *, cache_key: str) -> Any:
    if not path or not path.exists():
        return None
    try:
        mtime = path.stat().st_mtime
    except Exception:
        mtime = 0.0
    return _read_json_cached(str(path), mtime, cache_key)


def _dedupe(values: list[str]) -> list[str]:
    seen = set()
    cleaned: list[str] = []
    for value in values:
        text = value.strip()
        if not text or text in seen:
            continue
        cleaned.append(text)
        seen.add(text)
    return cleaned


def _parse_lines(text: str) -> list[str]:
    if not text:
        return []
    return _dedupe([line for line in text.replace(",", "\n").splitlines() if line.strip()])


def _update_list(data: dict[str, Any], key: str, add: list[str], remove: list[str]) -> None:
    current = list(data.get(key) or [])
    if add:
        current = _dedupe(current + add)
    if remove:
        remove_set = set(remove)
        current = [val for val in current if val not in remove_set]
    data[key] = current


def _count_from_records(records: Any, keys: list[str]) -> Counter:
    counter: Counter = Counter()
    if not isinstance(records, list):
        return counter
    for row in records:
        if not isinstance(row, dict):
            continue
        for key in keys:
            value = row.get(key)
            if isinstance(value, str):
                name = value.strip()
                if name:
                    counter[name] += 1
            elif isinstance(value, list):
                for entry in value:
                    name = str(entry).strip()
                    if name:
                        counter[name] += 1
    return counter


def _count_from_items(items: Any) -> Counter:
    counter: Counter = Counter()
    if not isinstance(items, list):
        return counter
    for row in items:
        if isinstance(row, dict):
            name = str(row.get("name") or "").strip()
            if not name:
                continue
            count_val = row.get("count")
            try:
                count = int(count_val) if count_val is not None else 1
            except Exception:
                count = 1
            counter[name] += max(count, 1)
        else:
            name = str(row).strip()
            if name:
                counter[name] += 1
    return counter


def _candidate_labels(counter: Counter, limit: int = 200) -> tuple[list[str], dict[str, str]]:
    labels: list[str] = []
    mapping: dict[str, str] = {}
    for name, count in counter.most_common(limit):
        label = f"{name} ({count})"
        labels.append(label)
        mapping[label] = name
    return labels, mapping


def _parse_job_id(text: str) -> Optional[int]:
    if not text:
        return None
    for token in reversed(text.split()):
        if token.isdigit():
            try:
                return int(token)
            except Exception:
                return None
    return None


def _apply_list_change(
    target: dict[str, Any],
    path: Path,
    key: str,
    add: list[str],
    remove: list[str],
    label: str,
) -> None:
    before = set(target.get(key) or [])
    _update_list(target, key, add, remove)
    user_lists.save_list(path, target)
    after = set(target.get(key) or [])
    added = sorted(after - before)
    removed = sorted(before - after)
    if added or removed:
        st.success(f"{label} 更新：+{len(added)} / -{len(removed)}")


def _render_simple_tab(
    *,
    title: str,
    key_name: str,
    counter: Counter,
    whitelist: dict[str, Any],
    blacklist: dict[str, Any],
    whitelist_path: Path,
    blacklist_path: Path,
    prefix: str,
) -> None:
    labels, mapping = _candidate_labels(counter)
    st.markdown(f"**候選 {title}**")
    selected = st.multiselect(
        "候選清單",
        labels,
        key=f"{prefix}_candidates",
    )
    add_candidates = [mapping[label] for label in selected if label in mapping]
    cols = st.columns(2)
    if cols[0].button(f"加入白名單", key=f"{prefix}_add_whitelist"):
        if add_candidates:
            _apply_list_change(
                whitelist,
                whitelist_path,
                key_name,
                add_candidates,
                [],
                f"{title} 白名單",
            )
    if cols[1].button(f"加入黑名單", key=f"{prefix}_add_blacklist"):
        if add_candidates:
            _apply_list_change(
                blacklist,
                blacklist_path,
                key_name,
                add_candidates,
                [],
                f"{title} 黑名單",
            )

    st.divider()
    st.markdown(f"**{title} 白名單**")
    current_whitelist = list(whitelist.get(key_name) or [])
    remove_whitelist = st.multiselect(
        "白名單項目",
        current_whitelist,
        key=f"{prefix}_whitelist_remove",
    )
    if st.button("移除選取白名單", key=f"{prefix}_whitelist_remove_btn"):
        if remove_whitelist:
            _apply_list_change(
                whitelist,
                whitelist_path,
                key_name,
                [],
                remove_whitelist,
                f"{title} 白名單",
            )
    manual_whitelist = st.text_area(
        "手動新增白名單（換行或逗號分隔）",
        key=f"{prefix}_whitelist_manual",
    )
    if st.button("新增白名單", key=f"{prefix}_whitelist_add_btn"):
        entries = _parse_lines(manual_whitelist)
        if entries:
            _apply_list_change(
                whitelist,
                whitelist_path,
                key_name,
                entries,
                [],
                f"{title} 白名單",
            )

    st.divider()
    st.markdown(f"**{title} 黑名單**")
    current_blacklist = list(blacklist.get(key_name) or [])
    remove_blacklist = st.multiselect(
        "黑名單項目",
        current_blacklist,
        key=f"{prefix}_blacklist_remove",
    )
    if st.button("移除選取黑名單", key=f"{prefix}_blacklist_remove_btn"):
        if remove_blacklist:
            _apply_list_change(
                blacklist,
                blacklist_path,
                key_name,
                [],
                remove_blacklist,
                f"{title} 黑名單",
            )
    manual_blacklist = st.text_area(
        "手動新增黑名單（換行或逗號分隔）",
        key=f"{prefix}_blacklist_manual",
    )
    if st.button("新增黑名單", key=f"{prefix}_blacklist_add_btn"):
        entries = _parse_lines(manual_blacklist)
        if entries:
            _apply_list_change(
                blacklist,
                blacklist_path,
                key_name,
                entries,
                [],
                f"{title} 黑名單",
            )


def _format_time(value: Optional[str]) -> str:
    if not value:
        return "未知"
    try:
        text = str(value).replace("Z", "+00:00")
        return datetime.fromisoformat(text).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(value)


def _truncate(text: str, limit: int = 60) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1] + "…"


def _confidence_threshold(metadata: Any, run_manifest: Any) -> float:
    for source in (metadata, run_manifest):
        if isinstance(source, dict):
            value = source.get("low_confidence_threshold")
            if value is None:
                continue
            try:
                return float(value)
            except Exception:
                continue
    return 0.5


def _low_flag(entry: Any, threshold: float) -> Optional[bool]:
    if not isinstance(entry, dict):
        return None
    low_flag = entry.get("low_confidence")
    if isinstance(low_flag, bool):
        return low_flag
    conf = entry.get("confidence") or entry.get("mission_confidence") or entry.get("score")
    if conf is None:
        return None
    try:
        return float(conf) < threshold
    except Exception:
        return None


def _low_confidence_stats(records: Any, threshold: float) -> tuple[int, int]:
    if not isinstance(records, list) or not records:
        return 0, 0
    low_n = 0
    total = 0
    for entry in records:
        flag = _low_flag(entry, threshold)
        if flag is None:
            continue
        total += 1
        if flag:
            low_n += 1
    return low_n, total


def _assess_confidence(*, missing_count: int, low_rate: Optional[float], sparse: bool) -> tuple[str, str]:
    if missing_count >= 2 or sparse or (low_rate is not None and low_rate >= 0.5):
        return "low", "低信心｜由於資料量或語境限制，以下結果僅供參考。"
    if missing_count == 0 and not sparse and (low_rate is None or low_rate < 0.25):
        return "high", "高信心｜本次分析資料完整，結果可作為整體理解參考。"
    return "medium", "中等信心｜部分分析結果可能不夠完整，建議搭配原文理解。"


def _select_book_name() -> Optional[str]:
    book_name = _get_query_param("book") or st.session_state.get("quickstart_book_name")
    if book_name:
        sanitized = sanitize_book_name(str(book_name))
        if sanitized:
            return sanitized

    if not OUTPUT_ROOT.exists():
        st.info("尚未找到分析輸出，請先在「一鍵開始」執行分析。")
        return None

    candidates = sorted([p.name for p in OUTPUT_ROOT.iterdir() if p.is_dir()])
    selected = st.selectbox("選擇已完成的小說", options=[""] + candidates)
    if not selected:
        st.info("請先選擇一本小說或回到「一鍵開始」。")
        return None
    return sanitize_book_name(selected)


def _extract_characters(
    items: Any,
    speaker_summary: Any,
    relations: Any,
    semantic_relations: Any,
    timeline: Any,
) -> list[dict[str, Any]]:
    counter: Counter[str] = Counter()

    if isinstance(items, list) and items:
        for entry in items:
            if isinstance(entry, dict):
                name = str(entry.get("name") or entry.get("character") or entry.get("item") or "").strip()
                if not name:
                    continue
                count = entry.get("count") or entry.get("n") or entry.get("freq") or 1
                try:
                    count = int(count)
                except Exception:
                    count = 1
                counter[name] += count
            elif isinstance(entry, str) and entry.strip():
                counter[entry.strip()] += 1
        if counter:
            return [{"角色": name, "出現次數": count} for name, count in counter.most_common(10)]

    if isinstance(speaker_summary, dict) and speaker_summary:
        for name, entries in speaker_summary.items():
            if not name:
                continue
            if isinstance(entries, list):
                counter[str(name)] += len(entries)
            else:
                counter[str(name)] += 1
        if counter:
            return [{"角色": name, "出現次數": count} for name, count in counter.most_common(10)]

    for source in (relations, semantic_relations, timeline):
        if isinstance(source, list) and source:
            for entry in source:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("character") or entry.get("speaker") or entry.get("subject")
                if not name:
                    continue
                counter[str(name)] += 1
            if counter:
                return [{"角色": name, "出現次數": count} for name, count in counter.most_common(10)]

    return []


def _extract_relationships(
    relations: Any,
    semantic_relations: Any,
    graph: Any,
    threshold: float,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    counter: Counter[tuple[str, str, str]] = Counter()
    low_flags: dict[tuple[str, str, str], bool] = {}

    sources = []
    if isinstance(relations, list) and relations:
        sources = relations
    elif isinstance(semantic_relations, list) and semantic_relations:
        sources = semantic_relations
    elif isinstance(graph, dict) and isinstance(graph.get("edges"), list):
        sources = graph.get("edges") or []

    for entry in sources:
        if not isinstance(entry, dict):
            continue
        left = (
            entry.get("character")
            or entry.get("speaker")
            or entry.get("source")
            or entry.get("subject")
            or ""
        )
        right = entry.get("item") or entry.get("target") or entry.get("object") or ""
        relation = (
            entry.get("verb")
            or entry.get("relation")
            or entry.get("mission_type")
            or entry.get("emotion")
            or entry.get("effect")
            or "互動"
        )
        left = str(left).strip()
        right = str(right).strip()
        relation = str(relation).strip()
        if not left or not right:
            continue
        key = (left, relation, right)
        counter[key] += 1
        low_flag = _low_flag(entry, threshold)
        if low_flag:
            low_flags[key] = True

    marks = 0
    for (left, relation, right), count in counter.most_common(10):
        row = {"角色 A": left, "關係": relation, "角色 B": right, "次數": count}
        if low_flags.get((left, relation, right)) and marks < 3:
            row["提示"] = "（可信度較低）"
            marks += 1
        rows.append(row)
    return rows


def _extract_timeline(
    timeline: Any,
    mission_timeline: Any,
    threshold: float,
) -> list[dict[str, Any]]:
    source = timeline if isinstance(timeline, list) and timeline else mission_timeline
    if not isinstance(source, list) or not source:
        return []
    rows: list[dict[str, Any]] = []
    marks = 0
    for idx, entry in enumerate(source[:8], start=1):
        if not isinstance(entry, dict):
            continue
        who = entry.get("character") or entry.get("speaker") or entry.get("subject") or ""
        event = entry.get("event") or entry.get("mission") or entry.get("sentence") or entry.get("summary") or ""
        event = _truncate(str(event), 80) if event else "（內容不足）"
        chapter = entry.get("chapter") or ""
        time_label = entry.get("time") or ""
        hint = " / ".join([str(v).strip() for v in (chapter, time_label) if v])
        row = {
            "序號": idx,
            "角色": str(who) if who else "未知",
            "事件": event,
            "章節/時間": hint or "-",
        }
        low_flag = _low_flag(entry, threshold)
        if low_flag and marks < 3:
            row["提示"] = "（可信度較低）"
            marks += 1
        rows.append(row)
    return rows


st.set_page_config(page_title="查看結果", layout="wide")

if _get_query_param("view") == "results":
    st.session_state["ui_mode"] = "user"

book_name = _select_book_name()
if not book_name:
    st.stop()

context = load_ui_context(book_name)
book_dir = context.book_root
if not book_dir.exists():
    telemetry.log_event_once(
        f"missing_output_{book_name}",
        "error_shown",
        book_name,
        meta={"code": "missing_output_dir"},
    )
    st.warning(f"找不到輸出資料夾：output/{book_name}/")
    st.stop()

run_id = context.chosen_run_id
resolve_result = context.resolve

if render_manifest_blocked(context, page_label="Results"):
    st.stop()

render_run_header(context)

if context.is_locked:
    auto_refresh_key = f"results_auto_refresh_{book_name}"
    auto_refresh = st.checkbox(
        "Auto refresh while pipeline is running",
        value=True,
        key=auto_refresh_key,
    )
    render_progress_panel(context, auto_refresh=auto_refresh, show_log_tail=True)

metadata = context.metadata if context.metadata_trusted else {}
run_manifest = context.run_manifest or {}

status_label = str(context.run_status or "").lower()
if status_label in {"partial", "failed", "canceled"}:
    if status_label == "partial":
        st.warning(f"Run status is partial; missing outputs may affect results. ({status_label})")
    elif status_label == "failed":
        st.error(f"Run status is failed; results may be incomplete. ({status_label})")
    else:
        st.info(f"Run status is canceled; results may be incomplete. ({status_label})")

finished_at = metadata.get("generated_at") or run_manifest.get("end_time") or run_manifest.get("ended_at")
finished_at = _format_time(finished_at)

st.title("分析結果總覽")
st.caption(f"書名：{book_name}")
st.caption(f"分析完成時間：{finished_at}")
if run_id:
    st.caption(f"Run id: {run_id}")
run_status = run_manifest.get("status") or metadata.get("status")
if run_status:
    st.caption(f"Run status: {run_status}")
last_rerun_key = f"results_last_rerun_job_{book_name}"
last_rerun = st.session_state.get(last_rerun_key)
if last_rerun:
    with st.expander("Last rerun job", expanded=True):
        job_id = last_rerun.get("job_id")
        started_at = last_rerun.get("started_at")
        status = None
        updated_at = None
        if job_id and DB_PATH.exists():
            try:
                job = db_read.get_job(DB_PATH, int(job_id))
            except FileNotFoundError:
                job = None
            except Exception:
                job = None
            if job:
                status = job.get("status")
                updated_at = job.get("updated_at")
        if job_id:
            st.write(f"Job id: {job_id}")
        if status:
            st.write(f"Status: {status}")
        if started_at:
            st.caption(f"Requested: {_format_time(started_at)}")
        if updated_at:
            st.caption(f"Updated: {formatters.format_ts(updated_at)}")
        if job_id and not status and not DB_PATH.exists():
            st.caption(f"Job database not found at {DB_PATH}.")
st.markdown("以下是系統從小說中自動整理出的角色、關係與事件概覽。")
if resolve_result.mode == "missing":
    st.warning("尚未找到分析輸出，請先完成分析。")
    telemetry.log_event_once(
        f"missing_outputs_{book_name}",
        "error_shown",
        book_name,
        run_id=run_id,
        meta={"code": "missing_outputs"},
    )
if st.session_state.pop("dev_mode_upgrade_notice", False):
    st.success("已切換為進階模式，左側會出現更多分析工具。")

def _load_artifact(name: str, default, *, cache_key: str):
    status = get_artifact_status(context, name)
    path = status.get("path")
    return _load_json(path, cache_key=cache_key) if path else default

run_manifest_path = context.manifest_paths.get("run_manifest")
manifest_mtime = None
if run_manifest_path and run_manifest_path.exists():
    try:
        manifest_mtime = int(run_manifest_path.stat().st_mtime)
    except Exception:
        manifest_mtime = None
run_cache_key = f"{run_id or 'none'}:{manifest_mtime or 'none'}"

items = _load_artifact("items.json", [], cache_key=run_cache_key)
speaker_summary = _load_artifact("speaker_summary.json", {}, cache_key=run_cache_key)
relations = _load_artifact("relations.json", [], cache_key=run_cache_key)
semantic_relations = _load_artifact("semantic_relations.json", [], cache_key=run_cache_key)
graph = _load_artifact("graph.json", {}, cache_key=run_cache_key)
timeline = _load_artifact("timeline.json", [], cache_key=run_cache_key)
if not timeline:
    timeline = _load_artifact("timeline_speaker.json", [], cache_key=run_cache_key)
if not timeline:
    timeline = _load_artifact("timeline_base.json", [], cache_key=run_cache_key)
mission_timeline = _load_artifact("mission_timeline.json", [], cache_key=run_cache_key)

threshold = _confidence_threshold(metadata if context.metadata_trusted else {}, run_manifest)
list_iteration = metadata.get("list_iteration") if isinstance(metadata, dict) else None
if list_iteration is not None:
    st.caption(f"名單迭代：{list_iteration}")

whitelist_path, blacklist_path = user_lists.list_paths(book_dir)
list_state_key = f"list_state_{book_name}"
if list_state_key not in st.session_state:
    st.session_state[list_state_key] = {
        "whitelist": user_lists.load_list(whitelist_path),
        "blacklist": user_lists.load_list(blacklist_path),
    }
lists_state = st.session_state[list_state_key]
whitelist = lists_state["whitelist"]
blacklist = lists_state["blacklist"]
if not whitelist_path.exists():
    user_lists.save_list(whitelist_path, whitelist)
if not blacklist_path.exists():
    user_lists.save_list(blacklist_path, blacklist)

char_counter = Counter()
if isinstance(speaker_summary, dict):
    for name, entries in speaker_summary.items():
        if not name:
            continue
        if isinstance(entries, list):
            char_counter[name] += max(len(entries), 1)
        else:
            char_counter[name] += 1
char_counter.update(_count_from_records(relations, ["character", "speaker", "subject"]))
char_counter.update(_count_from_records(semantic_relations, ["character", "speaker", "subject"]))
char_counter.update(_count_from_records(timeline, ["character", "speaker", "subject"]))

items_counter = _count_from_items(items)
items_counter.update(_count_from_records(relations, ["item", "object"]))
items_counter.update(_count_from_records(semantic_relations, ["item", "object"]))

places_counter = Counter()
places_counter.update(_count_from_records(timeline, ["location", "place"]))
places_counter.update(_count_from_records(semantic_relations, ["location", "place"]))

orgs_counter = _count_from_records(semantic_relations, ["org", "organization"])

time_counter = Counter()
time_counter.update(_count_from_records(timeline, ["time"]))
time_counter.update(_count_from_records(mission_timeline, ["time"]))

event_counter = Counter()
event_counter.update(_count_from_records(timeline, ["event"]))
event_counter.update(_count_from_records(mission_timeline, ["mission"]))

with st.expander("名單回饋 (List Feedback)", expanded=False):
    counts_wl = user_lists.list_counts(whitelist)
    counts_bl = user_lists.list_counts(blacklist)
    st.caption(
        "白名單："
        f"角色 {counts_wl.get('characters', 0)}｜物件 {counts_wl.get('items', 0)}｜地點 {counts_wl.get('places', 0)}"
    )
    st.caption(
        "黑名單："
        f"角色 {counts_bl.get('characters', 0)}｜物件 {counts_bl.get('items', 0)}｜地點 {counts_bl.get('places', 0)}"
    )
    rerun_cols = st.columns([1, 3])
    if rerun_cols[0].button("用名單重新分析", key="lists_rerun"):
        params = run_manifest.get("params") if isinstance(run_manifest, dict) else {}
        flags = params.get("flags") if isinstance(params, dict) else {}
        limit_chapters = params.get("limit_chapters") if isinstance(params, dict) else None
        limit_sentences = params.get("limit_sentences") if isinstance(params, dict) else None
        novel_path = Path("novels") / f"{book_name}.txt"
        if not novel_path.exists() and run_id:
            snapshot = resolver.run_inputs_dir(book_dir, run_id) / "source.txt"
            if snapshot.exists():
                novel_path = snapshot
        if not novel_path.exists():
            st.error("找不到小說檔案，請確認 novels/ 內存在對應檔案。")
        else:
            result = cli_actions.enqueue_job(
                book_name=book_name,
                novel_path=novel_path,
                limit_chapters=limit_chapters,
                limit_sentences=limit_sentences,
                flags=flags if isinstance(flags, dict) else {},
            )
            job_id = _parse_job_id(str(result.get("stdout", "")))
            if result.get("exit_code") != 0 or not job_id:
                st.error("重新分析排入失敗，請稍後再試。")
            else:
                cli_actions.start_worker_once()
                st.success(f"已排入重新分析任務：{job_id}")
                st.session_state[f"results_last_rerun_job_{book_name}"] = {"job_id": job_id, "started_at": datetime.now().isoformat()}
    tabs = st.tabs(["角色", "物件", "地點", "組織", "時間軸"])
    with tabs[0]:
        _render_simple_tab(
            title="角色",
            key_name="characters",
            counter=char_counter,
            whitelist=whitelist,
            blacklist=blacklist,
            whitelist_path=whitelist_path,
            blacklist_path=blacklist_path,
            prefix="lists_char",
        )
    with tabs[1]:
        _render_simple_tab(
            title="物件",
            key_name="items",
            counter=items_counter,
            whitelist=whitelist,
            blacklist=blacklist,
            whitelist_path=whitelist_path,
            blacklist_path=blacklist_path,
            prefix="lists_items",
        )
    with tabs[2]:
        _render_simple_tab(
            title="地點",
            key_name="places",
            counter=places_counter,
            whitelist=whitelist,
            blacklist=blacklist,
            whitelist_path=whitelist_path,
            blacklist_path=blacklist_path,
            prefix="lists_places",
        )
    with tabs[3]:
        _render_simple_tab(
            title="組織",
            key_name="orgs",
            counter=orgs_counter,
            whitelist=whitelist,
            blacklist=blacklist,
            whitelist_path=whitelist_path,
            blacklist_path=blacklist_path,
            prefix="lists_orgs",
        )
    with tabs[4]:
        st.markdown("**時間詞候選**")
        time_labels, time_map = _candidate_labels(time_counter)
        selected_times = st.multiselect(
            "候選時間詞",
            time_labels,
            key="lists_time_candidates",
        )
        chosen_times = [time_map[label] for label in selected_times if label in time_map]
        time_cols = st.columns(2)
        if time_cols[0].button("加入白名單時間", key="lists_time_wl_add"):
            if chosen_times:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "timeline",
                    chosen_times,
                    [],
                    "時間白名單",
                )
        if time_cols[1].button("加入黑名單時間", key="lists_time_bl_add"):
            if chosen_times:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "timeline",
                    chosen_times,
                    [],
                    "時間黑名單",
                )
        st.divider()
        st.markdown("**時間白名單**")
        wl_times = list(whitelist.get("timeline") or [])
        remove_wl_times = st.multiselect("白名單時間", wl_times, key="lists_time_wl_remove")
        if st.button("移除白名單時間", key="lists_time_wl_remove_btn"):
            if remove_wl_times:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "timeline",
                    [],
                    remove_wl_times,
                    "時間白名單",
                )
        manual_wl_times = st.text_area(
            "手動新增白名單時間",
            key="lists_time_wl_manual",
        )
        if st.button("新增白名單時間", key="lists_time_wl_add_manual"):
            entries = _parse_lines(manual_wl_times)
            if entries:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "timeline",
                    entries,
                    [],
                    "時間白名單",
                )
        st.divider()
        st.markdown("**時間黑名單**")
        bl_times = list(blacklist.get("timeline") or [])
        remove_bl_times = st.multiselect("黑名單時間", bl_times, key="lists_time_bl_remove")
        if st.button("移除黑名單時間", key="lists_time_bl_remove_btn"):
            if remove_bl_times:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "timeline",
                    [],
                    remove_bl_times,
                    "時間黑名單",
                )
        manual_bl_times = st.text_area(
            "手動新增黑名單時間",
            key="lists_time_bl_manual",
        )
        if st.button("新增黑名單時間", key="lists_time_bl_add_manual"):
            entries = _parse_lines(manual_bl_times)
            if entries:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "timeline",
                    entries,
                    [],
                    "時間黑名單",
                )

        st.divider()
        st.markdown("**事件篩選**")
        event_labels, event_map = _candidate_labels(event_counter)
        selected_events = st.multiselect(
            "候選事件",
            event_labels,
            key="lists_event_candidates",
        )
        chosen_events = [event_map[label] for label in selected_events if label in event_map]
        event_cols = st.columns(2)
        if event_cols[0].button("加入保留事件", key="lists_event_include_add"):
            if chosen_events:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "include_events",
                    chosen_events,
                    [],
                    "保留事件",
                )
        if event_cols[1].button("加入排除事件", key="lists_event_exclude_add"):
            if chosen_events:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "exclude_events",
                    chosen_events,
                    [],
                    "排除事件",
                )
        st.divider()
        st.markdown("**保留事件清單**")
        include_events = list(whitelist.get("include_events") or [])
        remove_include = st.multiselect("保留事件", include_events, key="lists_event_include_remove")
        if st.button("移除保留事件", key="lists_event_include_remove_btn"):
            if remove_include:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "include_events",
                    [],
                    remove_include,
                    "保留事件",
                )
        manual_include = st.text_area("手動新增保留事件", key="lists_event_include_manual")
        if st.button("新增保留事件", key="lists_event_include_manual_btn"):
            entries = _parse_lines(manual_include)
            if entries:
                _apply_list_change(
                    whitelist,
                    whitelist_path,
                    "include_events",
                    entries,
                    [],
                    "保留事件",
                )
        st.divider()
        st.markdown("**排除事件清單**")
        exclude_events = list(blacklist.get("exclude_events") or [])
        remove_exclude = st.multiselect("排除事件", exclude_events, key="lists_event_exclude_remove")
        if st.button("移除排除事件", key="lists_event_exclude_remove_btn"):
            if remove_exclude:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "exclude_events",
                    [],
                    remove_exclude,
                    "排除事件",
                )
        manual_exclude = st.text_area("手動新增排除事件", key="lists_event_exclude_manual")
        if st.button("新增排除事件", key="lists_event_exclude_manual_btn"):
            entries = _parse_lines(manual_exclude)
            if entries:
                _apply_list_change(
                    blacklist,
                    blacklist_path,
                    "exclude_events",
                    entries,
                    [],
                    "排除事件",
                )

characters = _extract_characters(items, speaker_summary, relations, semantic_relations, timeline)
relationships = _extract_relationships(relations, semantic_relations, graph, threshold=threshold)
timeline_rows = _extract_timeline(timeline, mission_timeline, threshold=threshold)

relations_source = relations if isinstance(relations, list) and relations else semantic_relations
timeline_source = timeline if isinstance(timeline, list) and timeline else mission_timeline
low_sem_n, sem_total = _low_confidence_stats(semantic_relations, threshold)
low_tl_n, tl_total = _low_confidence_stats(timeline_source, threshold)
low_total = low_sem_n + low_tl_n
conf_total = sem_total + tl_total
low_rate = (low_total / conf_total) if conf_total else None

has_items = isinstance(items, list) and len(items) > 0
has_relations = isinstance(relations_source, list) and len(relations_source) > 0
has_timeline = isinstance(timeline_source, list) and len(timeline_source) > 0
missing_count = 3 - sum([has_items, has_relations, has_timeline])
total_entries = len(characters) + len(relationships) + len(timeline_rows)
sparse = total_entries < 6

level, banner = _assess_confidence(
    missing_count=missing_count,
    low_rate=low_rate,
    sparse=sparse,
)
telemetry.log_event_once(
    f"view_results_{book_name}_{run_id or 'legacy'}",
    "view_results",
    book_name,
    run_id=run_id,
    meta={
        "confidence": level,
        "missing_outputs": missing_count,
    },
)
if level == "high":
    st.success(banner)
elif level == "low":
    st.warning(banner)
else:
    st.info(banner)

st.markdown("## 角色概覽")
st.caption("角色出現次數來自自動統計，可能合併或遺漏部分稱呼。")
if characters:
    st.dataframe(characters, hide_index=True, use_container_width=True)
    telemetry.log_event_once(
        f"section_characters_{book_name}_{run_id or 'legacy'}",
        "section_expand",
        book_name,
        run_id=run_id,
        meta={"section": "characters"},
    )
else:
    st.caption("此部分因資料不足未顯示。")

st.markdown("## 關係速覽")
st.caption("關係為語意推論結果，並非劇情明文敘述。")
if relationships:
    st.dataframe(relationships, hide_index=True, use_container_width=True)
    telemetry.log_event_once(
        f"section_relationships_{book_name}_{run_id or 'legacy'}",
        "section_expand",
        book_name,
        run_id=run_id,
        meta={"section": "relationships"},
    )
else:
    st.caption("此部分因資料不足未顯示。")

st.markdown("## 故事時間線精華")
st.caption("時間線為摘要排序，非原文逐句重現。")
if timeline_rows:
    st.dataframe(timeline_rows, hide_index=True, use_container_width=True)
    telemetry.log_event_once(
        f"section_timeline_{book_name}_{run_id or 'legacy'}",
        "section_expand",
        book_name,
        run_id=run_id,
        meta={"section": "timeline"},
    )
else:
    st.caption("此部分因資料不足未顯示。")

share_dir = share_utils.ensure_share_dir(book_dir)


def _render_share_image(title: str, rows: list[dict[str, Any]], filename: str, key_prefix: str) -> None:
    st.markdown(f"**{title}**")
    if not rows:
        st.caption("資料不足，暫無可分享內容。")
        return
    image_path = share_dir / filename
    exists = image_path.exists()
    button_label = "重新產生圖片" if exists else "產生圖片"
    if st.button(button_label, key=f"{key_prefix}_gen"):
        try:
            share_utils.render_table_image(
                title=title,
                book_name=book_name,
                rows=rows,
                out_path=image_path,
                overwrite=True,
            )
            telemetry.log_event(
                "generate_share_image",
                book_name,
                run_id=run_id,
                meta={"section": key_prefix},
            )
        except Exception:
            st.info("目前環境無法產生圖片，可改用下載報告。")
            telemetry.log_event(
                "error_shown",
                book_name,
                run_id=run_id,
                meta={"code": "share_image_failed", "section": key_prefix},
            )
            return
    if image_path.exists():
        st.image(str(image_path), use_column_width=True)
        payload = None
        try:
            payload = image_path.read_bytes()
        except Exception:
            payload = None
        st.download_button(
            "下載圖片",
            data=payload or b"",
            file_name=f"{book_name}_{key_prefix}.png",
            mime="image/png",
            key=f"{key_prefix}_dl",
            disabled=payload is None,
        )
        if payload is None:
            st.caption("圖片讀取失敗，請稍後再試。")
    else:
        st.caption("尚未產生圖片。")


def _build_share_link(name: str) -> str:
    base_path = (st.get_option("server.baseUrlPath") or "").strip("/")
    if base_path:
        path = f"/{base_path}/30_results?book={quote(name)}&view=results"
    else:
        path = f"/30_results?book={quote(name)}&view=results"
    address = st.get_option("server.address") or "localhost"
    if address == "0.0.0.0":
        address = "localhost"
    port = st.get_option("server.port")
    try:
        port_value = int(port) if port is not None else None
    except Exception:
        port_value = None
    if port_value:
        return f"http://{address}:{port_value}{path}"
    return path


st.markdown("## 分享圖片")
st.caption("適合傳給朋友或同事查看（僅含摘要內容）。")
share_cols = st.columns(3)
with share_cols[0]:
    _render_share_image("角色概覽", characters, "share_characters.png", "share_characters")
with share_cols[1]:
    _render_share_image("關係速覽", relationships, "share_relationships.png", "share_relationships")
with share_cols[2]:
    _render_share_image("故事時間線精華", timeline_rows, "share_timeline.png", "share_timeline")

st.markdown("## 分享連結")
st.caption("此連結僅在同一台機器、同一個 Streamlit app 內可用。")
share_link = _build_share_link(book_name)
if st.button("複製分享連結", key="share_link_btn"):
    st.session_state["share_link_notice"] = True
    telemetry.log_event(
        "copy_share_link",
        book_name,
        run_id=run_id,
    )
if st.session_state.get("share_link_notice"):
    st.caption("已產生分享連結，請複製下方內容並貼到瀏覽器網址列。")
st.text_input("分享連結", value=share_link, label_visibility="collapsed", key="share_link_value")

st.markdown("## 下一步")
if st.button("下載完整分析結果"):
    if hasattr(st, "switch_page"):
        st.switch_page("pages_user/40_downloads.py", query_params={"book": book_name})
    else:
        st.info("請從側邊欄切換到「下載輸出」。")

st.markdown("## 想更深入看看嗎？")
with st.container():
    st.markdown(
        "如果你想了解角色關係是如何推論的，或比較不同分析結果，\n"
        "可以切換到進階分析模式。"
    )
    prompt_cols = st.columns([1, 1])
    if prompt_cols[0].button("進階分析（開發者模式）", type="primary", key="upgrade_dev_results"):
        telemetry.log_event(
            "open_dev_mode",
            book_name,
            run_id=run_id,
            meta={"source": "results"},
        )
        st.session_state["ui_mode"] = "dev"
        st.session_state["dev_mode_upgrade_notice"] = True
        if hasattr(st, "rerun"):
            st.rerun()
        else:
            st.experimental_rerun()
    if prompt_cols[1].button("之後再說", key="upgrade_later_results"):
        st.caption("沒問題，隨時可以再來看看。")

with st.expander("如何解讀這些分析結果？"):
    st.markdown(
        "- 這是輔助理解工具，不是標準答案\n"
        "- 越常出現的角色或關係，代表系統越有把握\n"
        "- 若想驗證或調整推論，可使用進階分析模式"
    )

st.markdown("## 回饋")
st.caption("回饋內容只會儲存在本機 output 資料夾，不會上傳或分享。")
with st.form("feedback_form"):
    overall = st.select_slider("整體有用程度", options=[1, 2, 3, 4, 5], value=3)
    rating_cols = st.columns(3)
    with rating_cols[0]:
        rating_char = st.select_slider("角色區", options=[1, 2, 3, 4, 5], value=3)
    with rating_cols[1]:
        rating_rel = st.select_slider("關係區", options=[1, 2, 3, 4, 5], value=3)
    with rating_cols[2]:
        rating_tl = st.select_slider("時間線區", options=[1, 2, 3, 4, 5], value=3)

    confidence_feel = st.radio("你覺得這次結果的可信程度", options=["高", "中", "低"], horizontal=True)

    st.markdown("**常見問題（可複選）**")
    issues_cols = st.columns(2)
    with issues_cols[0]:
        issue_missing = st.checkbox("角色不完整", key="fb_missing_characters")
        issue_wrong_rel = st.checkbox("關係推論不準", key="fb_wrong_relations")
        issue_timeline = st.checkbox("時間線難理解", key="fb_timeline_confusing")
    with issues_cols[1]:
        issue_slow = st.checkbox("速度太慢", key="fb_too_slow")
        issue_other = st.checkbox("其他", key="fb_other")

    comment = st.text_area("補充說明（最多 300 字）", height=90)
    if len(comment) > 300:
        comment = comment[:300]
        st.caption("已自動截斷至 300 字。")

    submit_feedback = st.form_submit_button("送出回饋（儲存在本機）")

if submit_feedback:
    payload = {
        "ratings": {
            "overall_usefulness": overall,
            "character_section": rating_char,
            "relationship_section": rating_rel,
            "timeline_section": rating_tl,
        },
        "confidence_user_feel": confidence_feel,
        "issues": {
            "missing_characters": issue_missing,
            "wrong_relations": issue_wrong_rel,
            "timeline_confusing": issue_timeline,
            "too_slow": issue_slow,
            "other": issue_other,
        },
        "comment": comment.strip(),
    }
    if telemetry.save_feedback(book_name, run_id=run_id, payload=payload):
        telemetry.log_event(
            "feedback_submitted",
            book_name,
            run_id=run_id,
            meta={
                "overall": overall,
                "issues": [k for k, v in payload["issues"].items() if v],
            },
        )
        st.success("感謝你的回饋！")
    else:
        st.info("目前未開啟本機回饋儲存，因此不會保存。可在左側開啟。")
