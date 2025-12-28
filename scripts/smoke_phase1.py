from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils.ui_context import load_ui_context
from scripts import run_pipeline
from scripts.clean_output import clean_book_output


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def _backup_bytes(path: Path) -> Optional[bytes]:
    return path.read_bytes() if path.exists() else None


def _restore_bytes(path: Path, payload: Optional[bytes]) -> None:
    if payload is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _write_sample_text(path: Path) -> None:
    sample = (
        "Chapter 1\n"
        "John met Alice in the market.\n"
        "Alice carried a basket of apples.\n"
        "John asked about the price of fruit.\n"
        "A vendor smiled and offered a discount.\n"
        "Alice thanked the vendor and paid.\n"
        "\n"
        "Chapter 2\n"
        "At home, John washed the apples.\n"
        "Alice prepared the stove.\n"
        "The soup simmered on low heat.\n"
        "John added salt and pepper.\n"
        "Alice tasted the soup and nodded.\n"
        "They invited Bob to join them.\n"
        "Bob arrived with fresh bread.\n"
    )
    path.write_text(sample, encoding="utf-8")


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _run_pipeline(
    *,
    book_name: str,
    novel_path: Path,
    run_id: str,
    limit_chapters: int | None = None,
    limit_sentences: int | None = None,
    resume: bool = False,
) -> None:
    flags = {
        "skip_hybrid": True,
        "skip_zero_shot_task": True,
        "skip_zero_shot_action": True,
        "skip_zero_shot_emotion": True,
        "skip_zero_shot_emotion_strength": True,
        "skip_emotion_strength": True,
        "skip_speaker": False,
        "skip_graphs": True,
        "skip_mission_timeline": True,
        "skip_character_rel": True,
    }
    run_pipeline.run_pipeline(
        book_name=book_name,
        novel_path=str(novel_path),
        limit_chapters=limit_chapters,
        limit_sentences=limit_sentences,
        resume=resume,
        flags=flags,
        run_id_override=run_id,
    )


def main() -> None:
    book_name = "SMOKE_PHASE1"
    book_root = ROOT / "output" / book_name
    input_dir = ROOT / "input"
    vocab_path = input_dir / "vocab_overrides.json"
    whitelist_path = input_dir / "whitelist.json"
    blacklist_path = input_dir / "blacklist.json"

    vocab_backup = _backup_bytes(vocab_path)
    whitelist_backup = _backup_bytes(whitelist_path)
    blacklist_backup = _backup_bytes(blacklist_path)

    clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)

    try:
        with tempfile.TemporaryDirectory() as tmp:
            novel_path = Path(tmp) / "phase1_smoke.txt"
            _write_sample_text(novel_path)

            _run_pipeline(book_name=book_name, novel_path=novel_path, run_id="A")
            meta = _read_json(book_root / "_runs" / "A" / "metadata.json") or {}
            run_manifest_a = _read_json(book_root / "_runs" / "A" / "run_manifest.json") or {}

            applied = meta.get("applied_limits") or {}
            _assert(
                applied.get("limit_chapters") is None and applied.get("limit_sentences") is None,
                "applied_limits should be null for full runs (metadata.json)",
            )
            applied_manifest = run_manifest_a.get("applied_limits") or {}
            _assert(
                applied_manifest.get("limit_chapters") is None
                and applied_manifest.get("limit_sentences") is None,
                "applied_limits should be null for full runs (run_manifest.json)",
            )

            _run_pipeline(book_name=book_name, novel_path=novel_path, run_id="B", limit_chapters=1)
            context = load_ui_context(book_name, optional_run_id="A", output_root=ROOT / "output")
            _assert(context.chosen_run_id == "A", "explicit run_id should be honored")
            _assert(context.metadata_trusted, "per-run metadata should be trusted for selected run")

            _run_pipeline(book_name=book_name, novel_path=novel_path, run_id="A", resume=True)
            speaker_done = _read_json(book_root / "_runs" / "A" / ".work" / "65_speaker" / ".done") or {}
            _assert(speaker_done.get("cache_hit") is True, "speaker stage should cache-hit on resume")

            vocab_payload = {"action": {"test": ["foo"]}, "emotion": {}, "mission": {}}
            _write_json(vocab_path, vocab_payload)
            prev_fp = run_manifest_a.get("inputs_fingerprint")
            _run_pipeline(book_name=book_name, novel_path=novel_path, run_id="A", resume=True)
            run_manifest_a_after = _read_json(book_root / "_runs" / "A" / "run_manifest.json") or {}
            _assert(
                run_manifest_a_after.get("inputs_fingerprint") != prev_fp,
                "inputs_fingerprint should change after vocab update",
            )
            items_done = _read_json(book_root / "_runs" / "A" / ".work" / "10_items" / ".done") or {}
            _assert(items_done.get("cache_hit") is not True, "vocab change should invalidate cache")

            whitelist_path.parent.mkdir(parents=True, exist_ok=True)
            whitelist_path.write_text("{invalid", encoding="utf-8")
            _run_pipeline(book_name=book_name, novel_path=novel_path, run_id="C")
            run_manifest_c = _read_json(book_root / "_runs" / "C" / "run_manifest.json") or {}
            _assert(
                isinstance(run_manifest_c.get("run_warnings"), list) and run_manifest_c.get("run_warnings"),
                "invalid list file should surface run_warnings",
            )
            context_c = load_ui_context(book_name, optional_run_id="C", output_root=ROOT / "output")
            _assert(context_c.run_warnings, "UI context should surface run_warnings")
    finally:
        _restore_bytes(vocab_path, vocab_backup)
        _restore_bytes(whitelist_path, whitelist_backup)
        _restore_bytes(blacklist_path, blacklist_backup)
        clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)

    print("[smoke_phase1] OK")


if __name__ == "__main__":
    main()
