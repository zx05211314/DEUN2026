from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Optional

import streamlit as st

from app import share as share_utils
from app import telemetry
from app.utils.data_loaders import sanitize_book_name
from app.utils.ui_context import load_ui_context, get_artifact_status
from app.utils import output_contract, resolver
from app.components.run_header import render_run_header
from app.components.progress_view import render_progress_panel


OUTPUT_ROOT = Path("output")


def _get_query_param(name: str) -> Optional[str]:
    if hasattr(st, "query_params"):
        value = st.query_params.get(name)
    else:
        value = st.experimental_get_query_params().get(name)
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _zip_book_dir(book_dir: Path) -> tuple[bytes, list[str]]:
    buffer = io.BytesIO()
    skipped: list[str] = []
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in book_dir.rglob("*"):
            if not path.is_file():
                continue
            arcname = path.relative_to(book_dir.parent)
            try:
                zf.write(path, arcname.as_posix())
            except Exception:
                skipped.append(str(arcname.as_posix()))
    buffer.seek(0)
    return buffer.getvalue(), skipped


def _generate_html_report(book_dir: Path, book_name: str, *, overwrite: bool) -> bool:
    try:
        share_utils.create_html_report(book_dir, book_name, overwrite=overwrite)
        return True
    except Exception:
        st.info("目前無法產生摘要報告，可改用下載完整分析資料（ZIP）。")
        telemetry.log_event(
            "error_shown",
            book_name,
            meta={"code": "report_generate_failed"},
        )
        return False


st.set_page_config(page_title="下載輸出", layout="wide")
st.title("下載輸出")

book_name = _get_query_param("book") or st.session_state.get("quickstart_book_name")
if book_name:
    book_name = sanitize_book_name(str(book_name))

if not book_name:
    candidates = sorted([p.name for p in OUTPUT_ROOT.iterdir() if p.is_dir()]) if OUTPUT_ROOT.exists() else []
    selected = st.selectbox("選擇輸出資料夾", options=[""] + candidates)
    if not selected:
        st.info("請先選擇一本小說或回到「一鍵開始」。")
        st.stop()
    book_name = sanitize_book_name(selected)

context = load_ui_context(book_name)
render_run_header(context)
book_dir = context.book_root
if not book_dir.exists():
    telemetry.log_event_once(
        f"downloads_missing_{book_name}",
        "error_shown",
        book_name,
        meta={"code": "missing_output_dir"},
    )
    st.warning(f"找不到輸出資料夾：output/{book_name}/")
    st.stop()

st.caption(f"輸出資料夾：output/{book_name}/")

if context.is_locked:
    auto_refresh_key = f"downloads_auto_refresh_{book_name}"
    auto_refresh = st.checkbox(
        "Auto refresh while pipeline is running",
        value=False,
        key=auto_refresh_key,
    )
    render_progress_panel(context, auto_refresh=auto_refresh, show_log_tail=False)

zip_key = f"download_zip_{book_name}"
zip_skip_key = f"{zip_key}_skipped"
if st.button("建立 ZIP 檔（完整分析）", key="build_zip"):
    with st.spinner("正在打包輸出..."):
        zip_bytes, skipped = _zip_book_dir(book_dir)
        st.session_state[zip_key] = zip_bytes
        st.session_state[zip_skip_key] = skipped

zip_bytes = st.session_state.get(zip_key)
zip_skipped = st.session_state.get(zip_skip_key) or []
if zip_skipped:
    st.warning(f"ZIP skipped {len(zip_skipped)} files due to read errors.")
if zip_bytes:
    size_mb = len(zip_bytes) / (1024 * 1024)
    zip_clicked = st.download_button(
        "下載完整分析資料（ZIP）",
        data=zip_bytes,
        file_name=f"{book_name}_output.zip",
        mime="application/zip",
        key="download_zip",
    )
    if zip_clicked:
        telemetry.log_event(
            "download_zip",
            book_name,
            meta={"size_mb": round(size_mb, 2)},
        )
    st.caption(f"檔案大小：約 {size_mb:.1f} MB")

st.divider()

st.markdown("## 下載摘要報告")
st.caption("適合傳給朋友或同事快速了解內容，也可用於保存或列印。")

share_dir = share_utils.ensure_share_dir(book_dir)
report_path = share_dir / "summary.html"
report_exists = report_path.exists()

if report_exists:
    st.caption("已產生摘要報告，可直接下載。")
    if st.button("重新產生摘要報告", key="regen_html_report"):
        with st.spinner("正在重新產生摘要報告..."):
            _generate_html_report(book_dir, book_name, overwrite=True)
else:
    if st.button("產生摘要報告（HTML）", key="build_html_report"):
        with st.spinner("正在產生摘要報告..."):
            _generate_html_report(book_dir, book_name, overwrite=False)

if report_path.exists():
    report_bytes = None
    try:
        report_bytes = report_path.read_bytes()
    except Exception:
        report_bytes = None
    report_clicked = st.download_button(
        "下載摘要報告（HTML）",
        data=report_bytes or b"",
        file_name=f"{book_name}_summary.html",
        mime="text/html",
        key="download_html_report",
        disabled=report_bytes is None,
    )
    if report_clicked:
        size_kb = report_path.stat().st_size / 1024
        telemetry.log_event(
            "download_report_html",
            book_name,
            meta={"size_kb": round(size_kb, 1)},
        )


st.divider()

st.markdown("## Single-file downloads")
st.caption("Required files are downloadable; missing optional files are marked Missing.")

required_files = list(context.required_artifacts)
optional_files = list(output_contract.OPTIONAL_ARTIFACTS.values())

def _artifact_status(filename: str) -> dict:
    return get_artifact_status(context, filename)

def _render_artifact_downloads(title: str, files: list[str], *, required: bool) -> None:
    st.subheader(title)
    for filename in files:
        status = _artifact_status(filename)
        path = status.get("path")
        exists = bool(status.get("exists"))
        missing_reason = status.get("missing_reason")
        missing_detail = status.get("missing_detail")
        label = f"{filename} {'(required)' if required else '(optional)'}"
        if exists and path:
            payload = None
            try:
                payload = path.read_bytes()
            except Exception:
                payload = None
            st.download_button(
                f"Download {label}",
                data=payload or b"",
                file_name=path.name,
                key=f"download_{book_name}_{filename}",
                disabled=payload is None,
            )
            if payload is None:
                st.caption(f"Read failed: {filename}")
        else:
            st.download_button(
                f"Download {label}",
                data=b"",
                file_name=filename,
                disabled=True,
                key=f"download_{book_name}_{filename}",
            )
            detail = ""
            if missing_reason:
                detail = f" ({missing_reason})"
            if missing_detail:
                detail = f"{detail}: {missing_detail}"
            st.caption(f"Missing: {filename}{detail}")


_render_artifact_downloads("Required outputs", required_files, required=True)
_render_artifact_downloads("Optional outputs", optional_files, required=False)
