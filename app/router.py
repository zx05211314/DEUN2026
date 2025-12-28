from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import runpy

import streamlit as st

from app.mode import is_dev

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class PageSpec:
    path: str
    title: str
    url_path: str
    icon: str | None = None
    default: bool = False


USER_PAGES: list[PageSpec] = [
    PageSpec(
        path="pages_user/10_quickstart.py",
        title="一鍵開始（新手）",
        url_path="10_quickstart",
        default=True,
    ),
    PageSpec(
        path="pages_user/20_library.py",
        title="選擇 / 上傳小說",
        url_path="20_library",
    ),
    PageSpec(
        path="pages_user/30_results.py",
        title="查看結果",
        url_path="30_results",
    ),
    PageSpec(
        path="pages_user/40_downloads.py",
        title="下載輸出",
        url_path="40_downloads",
    ),
]

DEV_PAGES: list[PageSpec] = [
    PageSpec(
        path="pages_dev/05_run_launcher.py",
        title="分析啟動（Run Launcher）",
        url_path="05_run_launcher",
    ),
    PageSpec(
        path="pages_dev/10_runs.py",
        title="任務列表（Runs）",
        url_path="10_runs",
    ),
    PageSpec(
        path="pages_dev/20_run_detail.py",
        title="任務詳情（Run Detail）",
        url_path="20_run_detail",
    ),
    PageSpec(
        path="pages_dev/30_workers.py",
        title="Worker 狀態",
        url_path="30_workers",
    ),
    PageSpec(
        path="pages_dev/40_compare.py",
        title="結果比較（Compare Runs）",
        url_path="40_compare",
    ),
    PageSpec(
        path="pages_dev/50_quality.py",
        title="品質面板（Quality）",
        url_path="50_quality",
    ),
    PageSpec(
        path="pages_dev/60_feedback_analytics.py",
        title="回饋統計",
        url_path="60_feedback_analytics",
    ),
    PageSpec(
        path="pages_user/50_list_manager.py",
        title="List Manager",
        url_path="50_list_manager",
    ),
]


def _nav_available() -> bool:
    return hasattr(st, "navigation") and hasattr(st, "Page")


def _to_page(spec: PageSpec) -> "st.StreamlitPage":
    return st.Page(
        spec.path,
        title=spec.title,
        icon=spec.icon,
        url_path=spec.url_path,
        default=spec.default,
    )


def run_router() -> None:
    user_specs = USER_PAGES
    dev_specs = DEV_PAGES

    if _nav_available():
        user_pages = [_to_page(spec) for spec in user_specs]
        groups: dict[str, list["st.StreamlitPage"]] = {"一般使用者": user_pages}
        if is_dev():
            dev_pages = [_to_page(spec) for spec in dev_specs]
            groups["開發者"] = dev_pages
        nav = st.navigation(groups)
        nav.run()
        return

    available = user_specs + (dev_specs if is_dev() else [])
    selection = st.sidebar.radio(
        "導覽",
        options=[spec.title for spec in available],
    )
    spec = next(spec for spec in available if spec.title == selection)
    runpy.run_path(str(ROOT / spec.path), run_name="__main__")
