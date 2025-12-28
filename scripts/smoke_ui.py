from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Dict, Optional, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.components import progress_view, run_header
from app.utils import resolver
from app.utils.ui_context import UIContext, load_ui_context


def _safe_read_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _find_runs(output_root: Path) -> Dict[str, Optional[Tuple[str, str]]]:
    wanted = {"completed": None, "partial": None, "failed": None, "canceled": None}
    if not output_root.exists():
        return wanted
    for book_dir in sorted(output_root.iterdir()):
        if not book_dir.is_dir():
            continue
        runs_dir = resolver.runs_dir(book_dir)
        if not runs_dir.exists():
            continue
        for run_dir in sorted(runs_dir.iterdir()):
            if not run_dir.is_dir():
                continue
            manifest_path = resolver.run_manifest_path(book_dir, run_dir.name)
            if not manifest_path.exists():
                continue
            data = _safe_read_json(manifest_path)
            status = str(data.get("status") or "")
            if status in wanted and wanted[status] is None:
                wanted[status] = (book_dir.name, run_dir.name)
            if all(wanted.values()):
                return wanted
    return wanted


def _print_context_load(results: Dict[str, Optional[Tuple[str, str]]]) -> Dict[str, UIContext]:
    contexts: Dict[str, UIContext] = {}
    print("UI context load")
    for status, entry in results.items():
        if not entry:
            print(f"- {status}: MISSING")
            continue
        book, run_id = entry
        try:
            ctx = load_ui_context(book, optional_run_id=run_id)
            contexts[status] = ctx
            print(f"- {status}: OK ({book}/{run_id})")
        except Exception as exc:
            print(f"- {status}: ERROR ({book}/{run_id}) -> {exc}")
    return contexts


def _print_progress_parse() -> None:
    print("Progress parse")
    with tempfile.TemporaryDirectory() as tmp_dir:
        base = Path(tmp_dir)
        payloads = {
            "new": {
                "status": "running",
                "current_stage": "50_semantic",
                "stage_idx": 3,
                "stage_total": 10,
                "pct": 30,
                "message": "ok",
                "updated_at": "2025-01-01T00:00:00Z",
            },
            "old": {
                "status": "running",
                "stage": "50_semantic",
                "stage_idx": 3,
                "stage_total": 10,
                "percent": 30,
                "message": "ok",
                "updated_at": "2025-01-01T00:00:00Z",
            },
        }
        for label, payload in payloads.items():
            path = base / f"{label}.json"
            path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")
            snapshot = progress_view.read_progress_snapshot(path)
            ok = bool(snapshot)
            pct_known = snapshot.get("pct_known") if snapshot else None
            pct = snapshot.get("pct") if snapshot else None
            print(f"- {label}: ok={ok} pct_known={pct_known} pct={pct}")
        legacy = {"status": "running", "message": "no pct fields"}
        legacy_path = base / "legacy.json"
        legacy_path.write_text(json.dumps(legacy, ensure_ascii=True, indent=2), encoding="utf-8")
        legacy_snapshot = progress_view.read_progress_snapshot(legacy_path)
        pct_known = legacy_snapshot.get("pct_known") if legacy_snapshot else None
        print(f"- legacy: ok={bool(legacy_snapshot)} pct_known={pct_known}")


class _DummyStreamlit:
    def __getattr__(self, name):
        def _noop(*args, **kwargs):
            return None

        return _noop


def _dummy_context() -> UIContext:
    dummy_root = Path(".")
    resolve = resolver.ResolveResult(mode="missing", selected=None, reason="missing_all", warnings=[])
    return UIContext(
        book_name="dummy",
        book_root=dummy_root,
        resolve=resolve,
        chosen_run_id=None,
        run_status="unknown",
        banner_level="info",
        banner_message="Dummy context",
        artifacts_root=dummy_root,
        manifest_paths={
            "metadata_summary": dummy_root / "metadata_summary.json",
            "run_metadata": dummy_root / "metadata.json",
            "run_manifest": None,
            "stage_manifest": None,
        },
        manifest_health="Missing",
        manifest_health_reason="missing_file",
        progress_path=None,
        log_path=None,
        missing_required=[],
        present_required=[],
        required_artifacts=[],
        metadata={},
        run_manifest={},
        metadata_trusted=False,
        metadata_run_id=None,
        run_warnings=[],
        run_errors=[],
        is_locked=False,
        lock_run_id=None,
        lock_path=dummy_root / ".lock",
        errors=[],
        warnings=[],
    )


def _print_render_smoke(contexts: Dict[str, UIContext]) -> None:
    print("Render smoke")
    ctx = next(iter(contexts.values()), None) or _dummy_context()
    dummy = _DummyStreamlit()
    with mock.patch.object(run_header, "st", dummy), mock.patch.object(progress_view, "st", dummy):
        run_header.render_run_header(ctx)
        progress_view.render_progress_panel(ctx, auto_refresh=False, show_log_tail=False)
    print("- run_header/progress_view: OK")


def main() -> None:
    output_root = Path("output")
    runs = _find_runs(output_root)
    contexts = _print_context_load(runs)
    _print_progress_parse()
    _print_render_smoke(contexts)


if __name__ == "__main__":
    main()
