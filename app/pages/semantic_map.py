"""
小說語意圖譜主頁
Contract:
 - Input:  novels/<book_name>.txt  (上傳或既有檔，書名即檔名 stem)
 - Output: output/<book_name>/ 下列檔案：
     items.json, relations.json, relations_with_context.json, semantic_relations.json,
     timeline.json(含 speaker/voice/emotion_perspective/low_confidence),
     speaker_summary.json(若啟用), semantic_graph.json, graph.json,
     mission_timeline.json(若啟用), metadata.json, 其他推論檔。
 UI 僅讀取 output/<book_name>/，不讀取 output 根目錄。
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from importlib import util
from pathlib import Path
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from app.mode import render_mode_switcher
from scripts.clean_output import clean_book_output

from app.components.chapter_comparison_view import render_chapter_comparison
from app.components.downloads_view import render_downloads
from app.components.interaction_heatmap_view import render_interaction_heatmap
from app.components.metadata_view import render_metadata
from app.components.run_header import render_run_header
from app.components.manifest_block import render_manifest_blocked
from app.components.progress_view import render_progress_panel, read_progress_snapshot
from app.components.pov_shift_view import render_pov_shift_map
from app.components.role_comparison_view import render_role_comparison
from app.components.semantic_graphs import render_graphs
from app.components.semantic_overview import render_emotion_charts, render_overview_cards
from app.components.semantic_tables import render_tables
from app.components.speaker_summary_view import render_speaker_summary
from app.components.story_emotion_arc_view import render_story_emotion_arc
from app.components.timeline_view import render_timeline
from app.utils.consistency_checks import run_entity_consistency_checks
from app.utils import fs, resolver
from app.utils.ui_context import load_ui_context, get_artifact_status
from app.utils.run_ids import sanitize_run_id
from app.utils.data_loaders import (
    load_outputs,
    sanitize_book_name,
    validate_novel_input,
)
from app.utils.filters import apply_semantic_filters
from app.utils import output_contract
from app.utils.pipeline_flags import SKIP_FLAG_MAP
from app.utils.validate_outputs import validate_outputs

plotly_events_available = util.find_spec("streamlit_plotly_events") is not None
plotly_events = None
if plotly_events_available:
    from streamlit_plotly_events import plotly_events


def _optional_outputs(
    *,
    skip_graphs: bool,
    skip_mission_timeline: bool,
    skip_character_rel: bool,
) -> tuple[list[str], list[str]]:
    optional = list(output_contract.OPTIONAL_ARTIFACTS.values())
    disabled: set[str] = set()
    if skip_graphs:
        for key in ("graph", "inference_graph", "semantic_graph"):
            filename = output_contract.OPTIONAL_ARTIFACTS.get(key)
            if filename:
                disabled.add(filename)
    if skip_mission_timeline:
        filename = output_contract.OPTIONAL_ARTIFACTS.get("mission_timeline")
        if filename:
            disabled.add(filename)
    if skip_character_rel:
        filename = output_contract.OPTIONAL_ARTIFACTS.get("character_relations")
        if filename:
            disabled.add(filename)
    enabled = [name for name in optional if name not in disabled]
    skipped = [name for name in optional if name in disabled]
    return enabled, skipped


def _planned_outputs(
    *,
    skip_graphs: bool,
    skip_mission_timeline: bool,
    skip_character_rel: bool,
) -> tuple[list[str], list[str]]:
    required = list(output_contract.REQUIRED_ARTIFACTS.values())
    optional_enabled, optional_skipped = _optional_outputs(
        skip_graphs=skip_graphs,
        skip_mission_timeline=skip_mission_timeline,
        skip_character_rel=skip_character_rel,
    )
    return required + optional_enabled, optional_skipped


# ----------------------------------------------------------------------
# Pipeline helpers
# ----------------------------------------------------------------------


def run_pipeline_inline(
    book_name: str,
    novel_path: Path,
    limit_chapters: int,
    limit_sentences: int,
    zero_action: bool,
    zero_task: bool,
    zero_emotion: bool,
    zero_strength: bool,
    skip_graphs: bool,
    skip_emotion_strength: bool,
    skip_character_rel: bool,
    skip_mission_timeline: bool,
    skip_speaker: bool,
    preset: str | None = None,
    run_id: str | None = None,
    progress_callback=None,
):
    def _read_progress(path: Path) -> Dict[str, Any] | None:
        return read_progress_snapshot(path)
    def _friendly_stage(stage_id: str) -> str:
        mapping = {
            "00_ingest": "ingest",
            "10_items": "items",
            "20_relations": "relations",
            "30_context": "context",
            "40_inference": "inference",
            "50_semantic": "semantic",
            "60_timeline": "timeline",
            "65_speaker": "speaker",
            "70_mission_timeline": "mission_timeline",
            "75_character_rel": "character_rel",
            "80_graphs": "graphs",
            "90_metadata": "metadata",
            "99_manifest": "finalize",
        }
        return mapping.get(stage_id, stage_id or "starting")

    cmd = [
        "python",
        "-m",
        "scripts.run_pipeline",
        *( [f"--preset={preset}"] if preset else [] ),
        f"--book-name={book_name}",
        f"--novel-path={str(novel_path)}",
        f"--limit-chapters={limit_chapters}",
        f"--limit-sentences={limit_sentences}",
    ]
    if not zero_action:
        cmd.append(SKIP_FLAG_MAP["skip_zero_shot_action"])
    if not zero_task:
        cmd.append(SKIP_FLAG_MAP["skip_zero_shot_task"])
    if not zero_emotion:
        cmd.append(SKIP_FLAG_MAP["skip_zero_shot_emotion"])
    if not zero_strength:
        cmd.append(SKIP_FLAG_MAP["skip_zero_shot_emotion_strength"])
    if skip_graphs:
        cmd.append(SKIP_FLAG_MAP["skip_graphs"])
    if skip_emotion_strength:
        cmd.append(SKIP_FLAG_MAP["skip_emotion_strength"])
    if skip_character_rel:
        cmd.append(SKIP_FLAG_MAP["skip_character_rel"])
    if skip_mission_timeline:
        cmd.append(SKIP_FLAG_MAP["skip_mission_timeline"])
    if skip_speaker:
        cmd.append(SKIP_FLAG_MAP["skip_speaker"])
    safe_run_id = sanitize_run_id(run_id) if run_id else ""
    if safe_run_id:
        cmd.append(f"--run-id={safe_run_id}")

    if progress_callback:
        progress_callback("Starting pipeline", 5)

    progress_bar = st.progress(0.0)
    stage_box = st.empty()
    msg_box = st.empty()
    stall_box = st.empty()
    log_box = st.empty()

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )
    if proc.stdout:
        try:
            os.set_blocking(proc.stdout.fileno(), False)
        except Exception:
            pass

    run_dir = resolver.run_dir(resolver.book_dir(Path("output"), book_name), safe_run_id) if safe_run_id else None
    progress_path = run_dir / "progress.json" if run_dir else None
    captured_lines: List[str] = []
    last_percent = 0

    while True:
        if proc.stdout:
            line = ""
            try:
                line = proc.stdout.readline()
            except Exception:
                line = ""
            if line:
                captured_lines.append(line.rstrip("\n"))
                tail = "\n".join(captured_lines[-15:])
                log_box.code(tail)

        snapshot = _read_progress(progress_path) if progress_path else None
        if snapshot:
            percent = int(snapshot.get("pct") or 0)
            stage = snapshot.get("current_stage") or ""
            stage_idx = int(snapshot.get("stage_idx") or 0)
            stage_total = int(snapshot.get("stage_total") or 0)
            message = str(snapshot.get("message") or "")
            updated_at = str(snapshot.get("updated_at") or "")
            status = str(snapshot.get("status") or "")
            percent = min(max(percent, 0), 100)
            last_percent = percent
            progress_bar.progress(percent / 100.0)
            stage_label = _friendly_stage(stage)
            stage_box.markdown(
                f"**Progress**: {percent}% | **Stage**: `{stage_label}` | **Step**: {stage_idx}/{stage_total}"
            )
            msg_lines = []
            if message:
                msg_lines.append(message)
            if updated_at:
                msg_lines.append(f"Updated: `{updated_at}`")
            if status:
                msg_lines.append(f"Status: `{status}`")
            if msg_lines:
                msg_box.markdown("  \n".join(msg_lines))
            else:
                msg_box.markdown("Waiting for progress updates...")

            stalled = False
            if updated_at:
                try:
                    parsed = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                    if parsed.tzinfo is None:
                        parsed = parsed.replace(tzinfo=timezone.utc)
                    age = (datetime.now(timezone.utc) - parsed).total_seconds()
                    stalled = age > 60
                except Exception:
                    stalled = False
            if stalled:
                stall_box.warning("Progress has not updated for 60s; the pipeline may be stalled.")
            else:
                stall_box.empty()
        else:
            progress_bar.progress(last_percent / 100.0 if last_percent else 0.0)
            stage_box.markdown("**Progress**: 0% | **Stage**: `starting` | **Step**: 0/0")
            msg_box.markdown("Waiting for progress.json...")
            stall_box.empty()

        if proc.poll() is not None:
            break
        time.sleep(0.4)

    if proc.stdout:
        try:
            rest = proc.stdout.read()
        except Exception:
            rest = ""
        if rest:
            captured_lines.extend(rest.splitlines())

    out = "\n".join(captured_lines).strip()
    final_snapshot = _read_progress(progress_path) if progress_path else None
    if final_snapshot:
        last_percent = min(max(int(final_snapshot.get("pct") or 0), 0), 100)

    if proc.returncode != 0:
        if final_snapshot:
            stage_label = _friendly_stage(str(final_snapshot.get("current_stage") or ""))
            fail_message = str(final_snapshot.get("message") or "")
            msg_box.markdown(f"Failed at `{stage_label}`. {fail_message}")
        else:
            msg_box.markdown("Pipeline failed. See logs for details.")
        progress_bar.progress(last_percent / 100.0 if last_percent else 0.0)
        raise RuntimeError(out[-2000:] or "pipeline failed")

    progress_bar.progress(1.0)
    stage_box.markdown("**Progress**: 100% | **Stage**: `done`")
    if final_snapshot:
        msg_box.markdown(str(final_snapshot.get("message") or "completed"))
    else:
        msg_box.markdown("completed")
    if progress_callback:
        progress_callback("Pipeline completed", 100)
    return out


# ----------------------------------------------------------------------
# Sidebar controls
# ----------------------------------------------------------------------


def sidebar_controls():
    st.sidebar.title("小說語意圖譜")
    st.sidebar.checkbox("Dark Mode", value=True, disabled=True, help="Theme is controlled by Streamlit settings.")

    st.sidebar.subheader("選擇既有小說（novels/.txt）")
    novels_dir = Path("novels")
    existing_novels = [p.stem for p in novels_dir.glob("*.txt")] if fs.is_dir(novels_dir) else []
    selected_novel = st.sidebar.selectbox("既有小說", options=[""] + existing_novels)

    st.sidebar.subheader("上傳新小說")
    uploaded_file = st.sidebar.file_uploader("📘 上傳小說 (.txt)", type=["txt"])
    book_name_input = st.sidebar.text_input("書名（亦作輸出資料夾名）", value=selected_novel or "")
    sanitized_book_name = sanitize_book_name(book_name_input)
    if book_name_input and sanitized_book_name != book_name_input:
        st.sidebar.info(f"已移除不支援的符號，改為：{sanitized_book_name}")

    novel_path = None
    if selected_novel:
        novel_path_candidate = novels_dir / f"{selected_novel}.txt"
        if fs.exists(novel_path_candidate):
            novel_path = novel_path_candidate

    if uploaded_file and book_name_input:
        if not sanitized_book_name:
            st.sidebar.error("書名不可為空且需為有效的檔名。")
        else:
            novels_dir.mkdir(exist_ok=True)
            novel_path = novels_dir / f"{sanitized_book_name}.txt"
            novel_path.write_bytes(uploaded_file.getvalue())
            st.sidebar.success(f"已儲存至 {novel_path}")

    with st.sidebar.expander("分析選項", expanded=True):
        limit_chapters = st.number_input("限制章節數", min_value=1, max_value=2000, value=100)
        limit_sentences = st.number_input("限制句子數", min_value=50, max_value=50000, value=10000, step=50)

        zero_action = st.checkbox("啟用 zero-shot 行為", value=True)
        zero_task = st.checkbox("啟用 zero-shot 任務", value=True)
        zero_emotion = st.checkbox("啟用 zero-shot 情緒", value=True)
        zero_strength = st.checkbox("啟用 zero-shot 情緒強度", value=True)

        st.markdown("模組開關")
        skip_graphs = not st.checkbox("圖譜", value=True)
        skip_emotion_strength = not st.checkbox("情緒強度", value=True)
        skip_character_rel = not st.checkbox("角色-角色關係", value=True)
        skip_mission_timeline = not st.checkbox("任務時間線", value=True)
        skip_speaker = not st.checkbox("語者視角", value=True)

    output_root = Path("output")
    existing_outputs = [p.name for p in fs.iterdir(output_root) if fs.is_dir(p)]
    selected_output_book = st.sidebar.selectbox("已產出書目 (output/)", options=[""] + existing_outputs)

    dry_run = st.sidebar.checkbox("Dry run (validate + show planned outputs only)", value=False)
    clear_outputs = st.sidebar.checkbox("Clear previous runs before execution", value=False)

    return (
        sanitized_book_name,
        novel_path,
        selected_output_book,
        limit_chapters,
        limit_sentences,
        zero_action,
        zero_task,
        zero_emotion,
        zero_strength,
        skip_graphs,
        skip_emotion_strength,
        skip_character_rel,
        skip_mission_timeline,
        skip_speaker,
        dry_run,
        clear_outputs,
    )


# ----------------------------------------------------------------------
# Semantic filters
# ----------------------------------------------------------------------


def semantic_filters(semantic_data):
    st.info(
        "篩選提示：可依語者/敘事聲音/情感視角快速縮小範圍，並用關鍵字或「僅低信心」檢視潛在問題案例。",
        icon="ℹ️",
    )

    speakers = sorted({r.get("speaker", "") for r in semantic_data if r.get("speaker")})
    voices = sorted({r.get("voice", "") for r in semantic_data if r.get("voice")})
    perspectives = sorted(
        {r.get("emotion_perspective", "") for r in semantic_data if r.get("emotion_perspective")}
    )

    col1, col2, col3 = st.columns(3)
    with col1:
        speaker_sel = st.selectbox("語者", options=["全部"] + speakers, index=0)
    with col2:
        voice_sel = st.selectbox("語態", options=["全部"] + voices, index=0)
    with col3:
        persp_sel = st.selectbox("情緒來源", options=["全部"] + perspectives, index=0)
    keyword = st.text_input("句子/事件關鍵字過濾", value="")
    low_conf_only = st.checkbox("只顯示低信度項目", value=False)
    return speaker_sel, voice_sel, persp_sel, keyword, low_conf_only


def render_io_contract():
    st.subheader("Input / Output Contract")
    st.markdown(
        """
        **輸入資料夾（novels/）**：放置待分析的小說文字檔，預設支援 `.txt`。
        
        **選擇方式**：可從左側下拉選取現有檔案，或上傳檔案並指定書名（亦作輸出資料夾名）。
        
        **輸出資料夾（output/<book_name>/）**：分析後將產生下列主要檔案：
        - items.json
        - relations.json
        - semantic_relations.json
        - timeline.json
        - speaker_summary.json
        - graph.json / semantic_graph.json
        - metadata.json
        - mission_timeline.json
        - 其他衍生匯出（CSV/HTML，如有）
        
        Optional: clear output/<book_name>/ before running (scripts/clean_output.py).
        """
    )


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------


def main():
    render_mode_switcher()

    (
        book_name,
        novel_path,
        selected_output_book,
        limit_chapters,
        limit_sentences,
        zero_action,
        zero_task,
        zero_emotion,
        zero_strength,
        skip_graphs,
        skip_emotion_strength,
        skip_character_rel,
        skip_mission_timeline,
        skip_speaker,
        dry_run,
        clear_outputs,
    ) = sidebar_controls()

    render_io_contract()

    run_cols = st.sidebar.columns(2)

    run_clicked = run_cols[0].button("🚀 分析此小說", type="primary")

    run_mvp_clicked = run_cols[1].button("Run MVP")


    if run_clicked or run_mvp_clicked:
        is_valid, msg, sanitized_book_name, resolved_path = validate_novel_input(
            book_name, novel_path
        )
        if not is_valid or not resolved_path:
            st.sidebar.error(msg)
        else:
            output_dir = resolver.book_dir(Path("output"), sanitized_book_name)
            use_preset = run_mvp_clicked
            if use_preset:
                limit_chapters = 50
                limit_sentences = 5000
                skip_graphs = True
                skip_speaker = True
                skip_mission_timeline = True
                skip_character_rel = True
            planned_outputs, skipped_optional = _planned_outputs(
                skip_graphs=skip_graphs,
                skip_mission_timeline=skip_mission_timeline,
                skip_character_rel=skip_character_rel,
            )
            planned_outputs_text = "\n".join(f"- {name}" for name in planned_outputs)
            skipped_optional_text = "\n".join(f"- {name}" for name in skipped_optional)

            if dry_run:
                st.sidebar.info("Dry run：僅檢查輸入與預期輸出，未執行分析流程。")
                st.info(
                    "\n".join(
                        [
                            "Dry run：將不執行 pipeline。",
                            f"小說路徑：`{resolved_path}`",
                            f"輸出資料夾：`{output_dir}`",
                            "預期產物：",
                            planned_outputs_text,
                            f"清理步驟：正式執行前會清空 `{output_dir}`。",
                        ]
                    )
                )
                if skipped_optional:
                    st.info(
                        "\n".join(
                            [
                                "Optional outputs disabled by flags:",
                                skipped_optional_text,
                            ]
                        )
                    )
                st.session_state["selected_book"] = sanitized_book_name
                return

            run_id = f"ui_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{int(time.time() * 1000) % 1000:03d}"
            progress_bar = st.sidebar.progress(0, text="開始分析...")

            def update_progress(msg, pct):
                progress_bar.progress(min(max(int(pct), 0), 100), text=msg)

            try:
                if clear_outputs:
                    clean_book_output(sanitized_book_name, wipe_legacy=True)
                run_pipeline_inline(
                    book_name=sanitized_book_name,
                    novel_path=resolved_path,
                    limit_chapters=limit_chapters,
                    limit_sentences=limit_sentences,
                    zero_action=zero_action,
                    zero_task=zero_task,
                    zero_emotion=zero_emotion,
                    zero_strength=zero_strength,
                    skip_graphs=skip_graphs,
                    skip_emotion_strength=skip_emotion_strength,
                    skip_character_rel=skip_character_rel,
                    skip_mission_timeline=skip_mission_timeline,
                    skip_speaker=skip_speaker,
                    preset="mvp" if use_preset else None,
                    run_id=run_id,
                    progress_callback=update_progress,
                )
                st.sidebar.success("分析完成")
                st.session_state["selected_book"] = sanitized_book_name
            except Exception as e:
                st.sidebar.error(f"分析失敗：{e}")

    current_book = st.session_state.get("selected_book") or selected_output_book or book_name
    if not current_book:
        st.warning("請選擇或上傳一本小說。")
        return

    context = load_ui_context(current_book)
    current_book = context.book_name
    book_dir = context.book_root
    input_path = Path("novels") / f"{current_book}.txt"
    book_dir_exists = fs.exists(book_dir)
    if not fs.exists(input_path) and selected_output_book and current_book == selected_output_book and book_dir_exists:
        st.info("Novel input not found; showing existing outputs only.")
    if not fs.exists(input_path) and not (
        selected_output_book and current_book == selected_output_book and book_dir_exists
    ):
        st.warning(f"找不到小說輸入檔：{input_path}，請先上傳或放入 novels/。")
    if not book_dir_exists:
        st.warning(f"找不到分析輸出資料夾：{book_dir}，請先執行分析。")
        return

    if render_manifest_blocked(context, page_label="Semantic Map"):
        return

    validation_ok, validation_issues, validation_stats = validate_outputs(str(book_dir))

    st.subheader("Output Validation")
    if validation_ok:
        st.success("Output validation passed.")
    else:
        st.error("Output validation found issues.")
    st.json({"stats": validation_stats})

    if validation_issues:
        with st.expander("Validation issues (showing up to 20)", expanded=not validation_ok):
            st.write("\n".join(validation_issues[:20]))
    if validation_ok and validation_issues:
        st.info("Optional outputs missing or warnings detected; rendering available views.")
    if not validation_ok:
        if context.missing_required:
            details = []
            for name in context.missing_required:
                status = get_artifact_status(context, name)
                reason = status.get("missing_reason")
                details.append(f"{name} ({reason})" if reason else name)
            st.warning(f"Missing required outputs: {', '.join(details)}")
        st.info("Rendering stopped because required outputs are missing or invalid.")
        return

    if context.is_locked:
        auto_refresh_key = f"semantic_map_auto_refresh_{current_book}"
        auto_refresh = st.checkbox(
            "Auto refresh while pipeline is running",
            value=True,
            key=auto_refresh_key,
        )
        render_progress_panel(context, auto_refresh=auto_refresh, show_log_tail=True)

    try:
        outputs = load_outputs(book_dir)
    except FileNotFoundError as exc:
        render_run_header(context)
        st.error(str(exc))
        return
    registry = outputs.get("entity_registry")
    consistency = run_entity_consistency_checks(outputs, registry)

    with st.expander("實體正規化診斷", expanded=False):
        st.markdown(
            f"註冊檔載入狀態：{'已載入' if consistency.get('registry_loaded') else '未載入（使用原始名稱）'}"
        )
        st.markdown(f"註冊檔路徑：{consistency.get('registry_path', '')}")
        st.markdown(f"被封鎖的名稱筆數：{consistency.get('blocked_hits', 0)}")
        orphan = consistency.get("orphan_aliases", [])
        if orphan:
            st.write("未在註冊檔中的名稱（前 50 筆）：")
            st.dataframe(orphan[:50], use_container_width=True)
        st.write({"缺漏實體": consistency.get("missing", {})})

    st.title(f"語意關聯表 - {current_book}")
    render_run_header(context)
    render_metadata(outputs.get("metadata", {}), book_dir)

    speaker_sel, voice_sel, persp_sel, keyword, low_conf_only = semantic_filters(
        outputs.get("semantic_relations", [])
    )
    sem_filtered = apply_semantic_filters(
        outputs.get("semantic_relations", []),
        speaker_sel,
        voice_sel,
        persp_sel,
        keyword,
        low_conf_only,
    )

    render_overview_cards(sem_filtered)
    render_tables(sem_filtered)
    render_emotion_charts(sem_filtered)
    render_role_comparison(sem_filtered, outputs.get("speaker_summary", {}))
    render_interaction_heatmap(sem_filtered, registry=registry)
    render_graphs(outputs, sem_filtered)
    render_story_emotion_arc(outputs, sem_filtered)
    render_pov_shift_map(outputs, sem_filtered)
    render_chapter_comparison(outputs, sem_filtered)
    render_timeline(outputs.get("timeline", []), sem_filtered, plotly_events_available, plotly_events)
    render_speaker_summary(outputs.get("speaker_summary", {}))
    render_downloads(
        current_book,
        sem_filtered,
        outputs.get("speaker_summary", {}),
        outputs.get("metadata", {}),
        metadata_trusted=context.metadata_trusted,
        missing_required=context.missing_required,
    )

    st.subheader("其他分析結果")
    st.markdown("道具/能力")
    items = outputs.get("items", [])
    if items:
        st.dataframe(pd.DataFrame(items), width="stretch")
    else:
        st.info("尚無道具資料。")

    st.markdown("角色關係")
    if outputs.get("character_relations"):
        st.dataframe(pd.DataFrame(outputs.get("character_relations")), width="stretch")
    else:
        st.info("尚無角色關係資料。")


if __name__ == "__main__":
    main()
