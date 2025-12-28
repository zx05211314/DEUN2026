from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
import html
import json
from pathlib import Path
from typing import Any, Optional

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from app.utils import resolver


@dataclass(frozen=True)
class SummaryData:
    book_name: str
    finished_at: str
    confidence_level: str
    confidence_label: str
    confidence_message: str
    characters: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    timeline: list[dict[str, Any]]


def ensure_share_dir(book_dir: Path) -> Path:
    share_dir = book_dir / "share"
    share_dir.mkdir(parents=True, exist_ok=True)
    return share_dir


def _load_json(path: Optional[Path]) -> Any:
    if not path or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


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


def confidence_threshold(metadata: Any, run_manifest: Any) -> float:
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


def low_flag(entry: Any, threshold: float) -> Optional[bool]:
    if not isinstance(entry, dict):
        return None
    low_marker = entry.get("low_confidence")
    if isinstance(low_marker, bool):
        return low_marker
    conf = entry.get("confidence") or entry.get("mission_confidence") or entry.get("score")
    if conf is None:
        return None
    try:
        return float(conf) < threshold
    except Exception:
        return None


def low_confidence_stats(records: Any, threshold: float) -> tuple[int, int]:
    if not isinstance(records, list) or not records:
        return 0, 0
    low_n = 0
    total = 0
    for entry in records:
        flag = low_flag(entry, threshold)
        if flag is None:
            continue
        total += 1
        if flag:
            low_n += 1
    return low_n, total


def assess_confidence(
    *, missing_count: int, low_rate: Optional[float], sparse: bool
) -> tuple[str, str, str]:
    if missing_count >= 2 or sparse or (low_rate is not None and low_rate >= 0.5):
        return (
            "low",
            "低信心",
            "由於資料量或語境限制，以下結果僅供參考。",
        )
    if missing_count == 0 and not sparse and (low_rate is None or low_rate < 0.25):
        return (
            "high",
            "高信心",
            "本次分析資料完整，結果可作為整體理解參考。",
        )
    return (
        "medium",
        "中等信心",
        "部分分析結果可能不夠完整，建議搭配原文理解。",
    )


def extract_characters(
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


def extract_relationships(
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
        if low_flag(entry, threshold):
            low_flags[key] = True

    marks = 0
    for (left, relation, right), count in counter.most_common(10):
        row = {"角色 A": left, "關係": relation, "角色 B": right, "次數": count}
        if low_flags.get((left, relation, right)) and marks < 3:
            row["提示"] = "（可信度較低）"
            marks += 1
        rows.append(row)
    return rows


def extract_timeline(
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
        if low_flag(entry, threshold) and marks < 3:
            row["提示"] = "（可信度較低）"
            marks += 1
        rows.append(row)
    return rows


def build_summary(book_dir: Path, book_name: str) -> SummaryData:
    resolve_result = resolver.choose_run(book_dir)
    run_id = resolve_result.selected.run_id if resolve_result.selected else None

    metadata = _load_json(resolver.run_metadata_path(book_dir, run_id)) or {} if run_id else {}
    run_manifest = _load_json(resolver.run_manifest_path(book_dir, run_id)) if run_id else {}

    finished_at = metadata.get("generated_at") or run_manifest.get("end_time") or run_manifest.get("ended_at")
    finished_at = _format_time(finished_at)

    items = _load_json(resolver.resolve_artifact(book_dir, "items", run_id=run_id))
    speaker_summary = _load_json(resolver.resolve_artifact(book_dir, "speaker_summary", run_id=run_id))
    relations = _load_json(resolver.resolve_artifact(book_dir, "relations", run_id=run_id))
    semantic_relations = _load_json(resolver.resolve_artifact(book_dir, "semantic_relations", run_id=run_id))
    graph = _load_json(resolver.resolve_artifact(book_dir, "graph", run_id=run_id))
    timeline = _load_json(resolver.resolve_artifact(book_dir, "timeline", run_id=run_id))
    mission_timeline = _load_json(resolver.resolve_artifact(book_dir, "mission_timeline", run_id=run_id))

    threshold = confidence_threshold(metadata, run_manifest)

    characters = extract_characters(items, speaker_summary, relations, semantic_relations, timeline)
    relationships = extract_relationships(relations, semantic_relations, graph, threshold=threshold)
    timeline_rows = extract_timeline(timeline, mission_timeline, threshold=threshold)

    relations_source = relations if isinstance(relations, list) and relations else semantic_relations
    timeline_source = timeline if isinstance(timeline, list) and timeline else mission_timeline
    low_sem_n, sem_total = low_confidence_stats(semantic_relations, threshold)
    low_tl_n, tl_total = low_confidence_stats(timeline_source, threshold)
    low_total = low_sem_n + low_tl_n
    conf_total = sem_total + tl_total
    low_rate = (low_total / conf_total) if conf_total else None

    has_items = isinstance(items, list) and len(items) > 0
    has_relations = isinstance(relations_source, list) and len(relations_source) > 0
    has_timeline = isinstance(timeline_source, list) and len(timeline_source) > 0
    missing_count = 3 - sum([has_items, has_relations, has_timeline])
    total_entries = len(characters) + len(relationships) + len(timeline_rows)
    sparse = total_entries < 6

    level, label, message = assess_confidence(
        missing_count=missing_count,
        low_rate=low_rate,
        sparse=sparse,
    )

    return SummaryData(
        book_name=book_name,
        finished_at=finished_at,
        confidence_level=level,
        confidence_label=label,
        confidence_message=message,
        characters=characters,
        relationships=relationships,
        timeline=timeline_rows,
    )


def _html_table(rows: list[dict[str, Any]], empty_text: str) -> str:
    if not rows:
        return f"<p class=\"muted\">{html.escape(empty_text)}</p>"
    columns = list(rows[0].keys())
    header = "".join(f"<th>{html.escape(str(col))}</th>" for col in columns)
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{html.escape(str(row.get(col, '')))}</td>" for col in columns)
        body_rows.append(f"<tr>{cells}</tr>")
    body = "".join(body_rows)
    return f"<table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def _html_timeline(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "<p class=\"muted\">資料不足，尚無時間線摘要。</p>"
    items = []
    for row in rows:
        who = html.escape(str(row.get("角色", "")))
        event = html.escape(str(row.get("事件", "")))
        hint = html.escape(str(row.get("章節/時間", "")))
        tip = html.escape(str(row.get("提示", "")))
        tail = f"<span class=\"muted\">{hint}</span>" if hint else ""
        if tip:
            tail = f"{tail} {tip}".strip()
        items.append(f"<li><strong>{who}</strong>：{event} {tail}</li>")
    return "<ol>" + "".join(items) + "</ol>"


def build_html_report(summary: SummaryData) -> str:
    level_class = {
        "high": "badge-high",
        "medium": "badge-medium",
        "low": "badge-low",
    }.get(summary.confidence_level, "badge-medium")
    return (
        "<!doctype html>"
        "<html><head><meta charset=\"utf-8\">"
        f"<title>分析摘要 - {html.escape(summary.book_name)}</title>"
        "<style>"
        "body{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#1f2933;}"
        "h1{margin-bottom:4px;}"
        ".muted{color:#6b7280;font-size:13px;}"
        "table{border-collapse:collapse;width:100%;margin-top:8px;font-size:14px;}"
        "th,td{border:1px solid #e5e7eb;padding:6px 8px;text-align:left;}"
        "th{background:#f3f4f6;}"
        ".section{margin-top:24px;}"
        ".badge{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12px;margin-right:6px;}"
        ".badge-high{background:#d1fae5;color:#065f46;}"
        ".badge-medium{background:#e5e7eb;color:#374151;}"
        ".badge-low{background:#fee2e2;color:#991b1b;}"
        "ol{padding-left:18px;}"
        "li{margin-bottom:6px;}"
        "</style></head><body>"
        "<h1>分析摘要</h1>"
        f"<p><strong>書名：</strong>{html.escape(summary.book_name)}</p>"
        f"<p><strong>生成時間：</strong>{html.escape(summary.finished_at)}</p>"
        f"<p><span class=\"badge {level_class}\">{html.escape(summary.confidence_label)}</span>"
        f"{html.escape(summary.confidence_message)}</p>"
        "<div class=\"section\">"
        "<h2>角色概覽</h2>"
        + _html_table(summary.characters, "資料不足，尚無角色摘要。")
        + "</div>"
        "<div class=\"section\">"
        "<h2>關係速覽</h2>"
        + _html_table(summary.relationships, "資料不足，尚無關係摘要。")
        + "</div>"
        "<div class=\"section\">"
        "<h2>故事時間線精華</h2>"
        + _html_timeline(summary.timeline)
        + "</div>"
        "</body></html>"
    )


def create_html_report(book_dir: Path, book_name: str, overwrite: bool = False) -> Path:
    share_dir = ensure_share_dir(book_dir)
    report_path = share_dir / "summary.html"
    if report_path.exists() and not overwrite:
        return report_path
    summary = build_summary(book_dir, book_name)
    report_path.write_text(build_html_report(summary), encoding="utf-8")
    return report_path


def render_table_image(
    *,
    title: str,
    book_name: str,
    rows: list[dict[str, Any]],
    out_path: Path,
    max_rows: int = 10,
    overwrite: bool = False,
) -> Path:
    if not rows:
        raise ValueError("no rows to render")
    if out_path.exists() and not overwrite:
        return out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)

    rows = rows[:max_rows]
    columns = list(rows[0].keys())
    data = [[str(row.get(col, "")) for col in columns] for row in rows]

    width = max(6.0, 1.6 * len(columns))
    height = max(3.2, 1.2 + 0.45 * len(data))
    fig, ax = plt.subplots(figsize=(width, height))
    ax.axis("off")
    fig.subplots_adjust(top=0.78)

    table = ax.table(
        cellText=data,
        colLabels=columns,
        loc="center",
        cellLoc="left",
    )
    table.auto_set_font_size(False)
    table.set_fontsize(11)
    table.scale(1, 1.35)

    fig.text(0.02, 0.96, title, fontsize=16, weight="bold", ha="left", va="top")
    fig.text(0.02, 0.90, f"書名：{book_name}", fontsize=11, ha="left", va="top", color="#4b5563")

    fig.savefig(out_path, dpi=160, bbox_inches="tight")
    plt.close(fig)
    return out_path
