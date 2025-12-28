from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional

import streamlit as st

from app import telemetry
from app.jobs_ui import cli_actions, db_read, run_manifest
from app.components.progress_view import render_progress_panel
from app.components.run_header import render_run_header
from app.utils import resolver
from app.utils.data_loaders import sanitize_book_name
from app.utils.ui_context import load_ui_context, get_artifact_status
from scripts.clean_output import clean_book_output


NOVELS_DIR = Path("novels")
OUTPUT_ROOT = Path("output")
DB_PATH = Path(".jobs") / "deun_jobs.sqlite"

MVP_LIMIT_CHAPTERS = 50
MVP_LIMIT_SENTENCES = 5000
MVP_FLAGS: Dict[str, Any] = {
    "skip_graphs": True,
    "skip_speaker": True,
    "skip_mission_timeline": True,
    "skip_character_rel": True,
}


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


def _output_has_content(book_dir: Path) -> bool:
    if not book_dir.exists():
        return False
    try:
        return any(book_dir.iterdir())
    except Exception:
        return False


def _load_json(path: Optional[Path]) -> Any:
    if not path or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _count_list(path: Optional[Path]) -> int:
    data = _load_json(path)
    if isinstance(data, list):
        return len(data)
    return 0


def _collect_output_meta(book_dir: Path) -> tuple[dict[str, Any], Optional[str]]:
    context = load_ui_context(book_dir.name, output_root=book_dir.parent)
    run_id = context.chosen_run_id

    def _artifact_path(name: str) -> Optional[Path]:
        status = get_artifact_status(context, name)
        return status.get("path")

    metadata_path = context.manifest_paths.get("run_metadata")
    outputs = {
        "metadata": bool(metadata_path and metadata_path.exists()),
    }
    for key in ("items", "relations", "timeline", "graph"):
        path = _artifact_path(f"{key}.json")
        outputs[key] = bool(path and path.exists())

    relations_path = _artifact_path("relations.json")
    semantic_path = _artifact_path("semantic_relations.json")
    timeline_path = _artifact_path("timeline.json")
    mission_path = _artifact_path("mission_timeline.json")

    counts = {
        "characters": _count_list(_artifact_path("items.json")),
        "relations": _count_list(relations_path) or _count_list(semantic_path),
        "events": _count_list(timeline_path) or _count_list(mission_path),
    }

    return {"outputs": outputs, "counts": counts}, run_id


def _find_run_manifest_for_job(
    output_root: Path,
    book_name: str,
    job_id: int,
) -> Optional[Dict[str, Any]]:
    candidates = run_manifest.list_job_manifests(output_root, book_query=book_name, limit=0)
    for candidate in candidates:
        if str(candidate.get("job_id") or "") == str(job_id):
            return candidate
    return None


def _status_label(status: str) -> tuple[str, str]:
    if status in {"queued", "retry"}:
        return "已排入佇列", "等待開始"
    if status == "running":
        return "分析中", "內容分析進行中"
    if status in {"succeeded", "completed", "success", "partial"}:
        return "完成", "分析已完成"
    if status in {"failed", "canceled"}:
        return "失敗", "分析未完成"
    return "未知", "狀態未知"


def _show_status_panel(
    *,
    book_name: str,
    job_id: int,
    output_root: Path,
    auto_refresh: bool,
) -> Optional[str]:
    status = "unknown"
    job = None
    try:
        job = db_read.get_job(DB_PATH, job_id)
        if job:
            status = job.get("status") or "unknown"
    except FileNotFoundError:
        status = "missing_db"

    if status == "missing_db":
        st.warning("尚未建立分析任務資料庫。請確認背景分析服務是否可用。")
        return None
    if not job:
        st.info("正在等待任務資訊...")
        return None

    label, detail = _status_label(status)
    if label == "完成":
        st.success(f"狀態：{label}")
    elif label == "失敗":
        st.error(f"狀態：{label}")
    else:
        st.info(f"狀態：{label}")
    st.caption(detail)

    if status in {"queued", "retry"}:
        st.caption("如果長時間停留在佇列，請確認背景分析服務已啟動。")
        running_job = None
        try:
            running_job = db_read.get_running_job_for_book(DB_PATH, book_name)
        except FileNotFoundError:
            running_job = None
        if running_job:
            st.info(f"同一本書已有執行中的工作 (job id: {running_job.get('id')})，將在前一個工作完成後開始。")

    run_entry = _find_run_manifest_for_job(output_root, book_name, job_id)
    if run_entry:
        run_id = run_entry.get("run_id")
        if run_id:
            st.caption(f"Run id: {run_id}")
            st.session_state["qs_last_run_id"] = str(run_id)
            context = load_ui_context(book_name, optional_run_id=str(run_id), output_root=output_root)
            render_progress_panel(context, run_id=str(run_id), auto_refresh=auto_refresh, show_log_tail=True)
    elif status == "running":
        st.progress(0.05, text="Progress pending")

    if auto_refresh and status in {"queued", "retry"}:
        time.sleep(1.0)
        if hasattr(st, "rerun"):
            st.rerun()
        else:
            st.experimental_rerun()
    if auto_refresh and status == "running" and not run_entry:
        time.sleep(1.0)
        if hasattr(st, "rerun"):
            st.rerun()
        else:
            st.experimental_rerun()
    return status


def _switch_page(page: str, *, book_name: str) -> None:
    if hasattr(st, "switch_page"):
        st.switch_page(page, query_params={"book": book_name})
    else:
        st.info("請從側邊欄切換頁面。")


st.set_page_config(page_title="一鍵開始（新手）", layout="wide")
st.title("一鍵開始（新手）")
st.caption("零設定、一步啟動，快速產生分析結果。")
if st.session_state.pop("dev_mode_upgrade_notice", False):
    st.success("已切換為進階模式，左側會出現更多分析工具。")

st.markdown("### 1) 選擇來源")
source = st.radio(
    "資料來源",
    options=["選擇既有小說", "上傳新小說"],
    horizontal=True,
    key="qs_source",
)

novel_path: Optional[Path] = None
auto_book_name = ""

if source == "選擇既有小說":
    novels = sorted({p.stem for p in NOVELS_DIR.glob("*.txt")} if NOVELS_DIR.exists() else [])
    if not novels:
        st.info("尚未找到 novels/*.txt，可改用「上傳新小說」。")
    selected = st.selectbox("選擇既有小說", options=[""] + novels, key="qs_existing")
    if selected:
        novel_path = NOVELS_DIR / f"{selected}.txt"
        auto_book_name = selected
else:
    uploaded = st.file_uploader("上傳新小說 (.txt)", type=["txt"], key="qs_upload")
    if uploaded:
        raw_stem = Path(uploaded.name).stem
        safe_stem = sanitize_book_name(raw_stem)
        if not safe_stem:
            st.error("檔名無法作為書名，請更換檔名後再試。")
        else:
            NOVELS_DIR.mkdir(exist_ok=True)
            save_path = NOVELS_DIR / f"{safe_stem}.txt"
            if save_path.exists():
                st.warning(f"偵測到同名小說，將覆寫：{save_path.name}")
            save_path.write_bytes(uploaded.getvalue())
            st.success(f"已上傳：{save_path.name}")
            st.session_state["qs_uploaded_path"] = str(save_path)
            st.session_state["qs_uploaded_stem"] = safe_stem

    uploaded_path = st.session_state.get("qs_uploaded_path")
    if uploaded_path:
        candidate = Path(uploaded_path)
        if candidate.exists():
            novel_path = candidate
            auto_book_name = st.session_state.get("qs_uploaded_stem", candidate.stem)

st.markdown("### 2) 書名與輸出位置")
if auto_book_name and st.session_state.get("qs_last_auto") != auto_book_name:
    st.session_state["qs_book_name"] = auto_book_name
    st.session_state["qs_last_auto"] = auto_book_name

book_name_input = st.text_input("書名（輸出資料夾名稱）", key="qs_book_name")
sanitized_book_name = sanitize_book_name(book_name_input)
if book_name_input and sanitized_book_name != book_name_input:
    st.caption(f"已移除不合法字元：{sanitized_book_name}")

output_dir = resolver.book_dir(OUTPUT_ROOT, sanitized_book_name)
if sanitized_book_name:
    st.caption(f"輸出位置：output/{sanitized_book_name}/")

st.markdown("### 3) 一鍵開始分析")
output_exists = sanitized_book_name and _output_has_content(output_dir)
overwrite_policy = "保留既有輸出並新增一次分析"
confirm_existing = True

if output_exists:
    st.warning("偵測到既有輸出資料夾，請選擇處理方式。")
    overwrite_policy = st.radio(
        "處理方式",
        options=[
            "保留既有輸出並新增一次分析",
            "清空舊輸出後重新分析",
        ],
        key="qs_output_policy",
    )
    confirm_existing = st.checkbox("我已了解並同意以上選項", key="qs_output_confirm")

start_clicked = st.button("一鍵開始分析", type="primary")
if start_clicked:
    if not novel_path or not novel_path.exists():
        st.error("請先選擇或上傳小說檔案。")
    elif not sanitized_book_name:
        st.error("請輸入有效的書名。")
    elif output_exists and not confirm_existing:
        st.error("請先確認輸出處理方式。")
    else:
        running_job = None
        try:
            running_job = db_read.get_running_job_for_book(DB_PATH, sanitized_book_name)
        except FileNotFoundError:
            running_job = None
        if output_exists and overwrite_policy == "清空舊輸出後重新分析":
            if running_job:
                cancel_result = cli_actions.cancel_job(int(running_job.get("id") or 0))
                if cancel_result.get("exit_code") == 0:
                    st.info(f"已要求停止正在執行的工作 (job id: {running_job.get('id')})")
                else:
                    st.warning("無法停止正在執行的工作，新的分析可能會排隊等待。")
            with st.spinner("正在清空既有輸出..."):
                try:
                    clean_book_output(
                        sanitized_book_name,
                        wipe_runs=True,
                        wipe_legacy=True,
                    )
                except Exception as exc:
                    st.error(f"清空輸出失敗：{exc}")
                    telemetry.log_event(
                        "error_shown",
                        sanitized_book_name,
                        meta={"code": "clean_output_failed"},
                    )
                    st.stop()

        result = cli_actions.enqueue_job(
            book_name=sanitized_book_name,
            novel_path=novel_path,
            limit_chapters=MVP_LIMIT_CHAPTERS,
            limit_sentences=MVP_LIMIT_SENTENCES,
            flags=MVP_FLAGS,
        )
        job_id = _parse_job_id(str(result.get("stdout", "")))
        if result.get("exit_code") != 0 or not job_id:
            st.error("啟動分析失敗，請稍後再試。")
            with st.expander("錯誤詳情"):
                st.code(result.get("stderr") or result.get("stdout") or "No details")
            telemetry.log_event(
                "error_shown",
                sanitized_book_name,
                meta={"code": "run_enqueue_failed"},
            )
        else:
            st.session_state["quickstart_job_id"] = job_id
            st.session_state["quickstart_book_name"] = sanitized_book_name
            st.session_state["quickstart_novel_path"] = str(novel_path)
            st.session_state["quickstart_started_at"] = time.time()
            worker_result = cli_actions.start_worker_once()
            if worker_result.get("exit_code") != 0:
                st.warning("無法自動啟動背景 worker，請確認環境設定。")
            source_label = "existing" if source == "選擇既有小說" else "upload"
            output_policy = "clean" if output_exists and overwrite_policy == "清空舊輸出後重新分析" else "append"
            telemetry.log_event(
                "run_started",
                sanitized_book_name,
                meta={
                    "job_id": job_id,
                    "source": source_label,
                    "output_policy": output_policy,
                },
            )
            st.success("已建立分析任務，正在排入佇列。")
            if hasattr(st, "rerun"):
                st.rerun()
            else:
                st.experimental_rerun()

st.markdown("### 4) 狀態與進度")
active_book = st.session_state.get("quickstart_book_name")
active_job_id = st.session_state.get("quickstart_job_id")

if active_book and active_job_id:
    if sanitized_book_name and sanitized_book_name != active_book:
        st.caption(f"目前追蹤：{active_book}")
    if not DB_PATH.exists():
        telemetry.log_event_once(
            "qs_missing_db",
            "error_shown",
            active_book,
            meta={"code": "missing_db"},
        )
    auto_refresh = st.checkbox("自動刷新", value=True, key="qs_auto_refresh")
    book_dir = resolver.book_dir(OUTPUT_ROOT, active_book)
    status = _show_status_panel(
        book_name=active_book,
        job_id=int(active_job_id),
        output_root=OUTPUT_ROOT,
        auto_refresh=auto_refresh,
    )
    if status in {"succeeded", "completed", "success", "partial", "failed", "canceled"}:
        run_id_for_header = st.session_state.get("qs_last_run_id")
        context = load_ui_context(active_book, optional_run_id=run_id_for_header, output_root=OUTPUT_ROOT)
        render_run_header(context)
    if status in {"succeeded", "completed", "success", "partial"}:
        meta, run_id = _collect_output_meta(book_dir)
        meta["job_id"] = active_job_id
        telemetry.log_event_once(
            f"qs_run_completed_{active_book}_{active_job_id}",
            "run_completed",
            active_book,
            run_id=run_id,
            meta=meta,
        )
    elif status in {"failed", "canceled"}:
        telemetry.log_event_once(
            f"qs_run_failed_{active_book}_{active_job_id}",
            "run_failed",
            active_book,
            meta={"status": status, "job_id": active_job_id},
        )
    if status in {"succeeded", "completed", "success", "partial"}:
        st.info("你可以在結果頁查看摘要，或切換到進階模式進行更細緻的分析。")
        if st.button("進階分析（開發者模式）", key="qs_upgrade_dev"):
            telemetry.log_event(
                "open_dev_mode",
                active_book,
                meta={"source": "quickstart"},
            )
            st.session_state["ui_mode"] = "dev"
            st.session_state["dev_mode_upgrade_notice"] = True
            if hasattr(st, "rerun"):
                st.rerun()
            else:
                st.experimental_rerun()
else:
    st.info("尚未開始分析，完成上方步驟後即可查看進度。")

st.markdown("### 5) 查看結果")
candidate_book = active_book or sanitized_book_name
if candidate_book:
    book_dir = resolver.book_dir(OUTPUT_ROOT, candidate_book)
    if resolver.is_locked(book_dir):
        st.info("分析進行中，完成後將可查看結果。")
    elif _output_has_content(book_dir):
        cols = st.columns(2)
        if cols[0].button("查看結果"):
            _switch_page("pages_user/30_results.py", book_name=candidate_book)
        if cols[1].button("下載輸出"):
            _switch_page("pages_user/40_downloads.py", book_name=candidate_book)
    else:
        st.caption("完成分析後會顯示結果入口。")
