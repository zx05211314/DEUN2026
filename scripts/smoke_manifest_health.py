from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import output_contract
from app.utils.normalize import NORMALIZATION_VERSION
from app.utils.ui_context import load_ui_context
from scripts.clean_output import clean_book_output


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


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _manifest_payload(book_name: str, run_id: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "book": book_name,
        "status": "running",
        "pipeline_version": "smoke",
        "inputs_fingerprint_components": {
            "contract_version": output_contract.CONTRACT_VERSION,
            "normalization_version": NORMALIZATION_VERSION,
        },
    }


def main() -> None:
    book_name = "SMOKE_MANIFEST_HEALTH"
    run_id = "RUN1"
    book_root = clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)
    manifest_path = book_root / "_runs" / run_id / "run_manifest.json"
    _write_json(manifest_path, _manifest_payload(book_name, run_id))

    backup = _backup_bytes(manifest_path)
    try:
        manifest_path.unlink(missing_ok=True)
        ctx_missing = load_ui_context(book_name, optional_run_id=run_id, output_root=ROOT / "output")
        _assert(ctx_missing.chosen_run_id == run_id, "missing manifest must not change selected run")
        _assert(ctx_missing.resolve.reason == "explicit", "missing manifest must keep explicit selection")
        _assert(ctx_missing.manifest_health == "Missing", "manifest_health should be Missing")
        _assert(ctx_missing.manifest_health_reason == "missing_file", "missing reason should be missing_file")

        _restore_bytes(manifest_path, backup)

        manifest_path.write_text("{", encoding="utf-8")
        ctx_corrupt = load_ui_context(book_name, optional_run_id=run_id, output_root=ROOT / "output")
        _assert(ctx_corrupt.chosen_run_id == run_id, "corrupt manifest must not change selected run")
        _assert(ctx_corrupt.resolve.reason == "manifest_bad", "corrupt manifest should be manifest_bad")
        _assert(ctx_corrupt.manifest_health == "Corrupt", "manifest_health should be Corrupt")
        _assert(
            ctx_corrupt.manifest_health_reason == "unreadable_json",
            "corrupt manifest reason should be unreadable_json",
        )
        _assert(
            any("Run manifest unreadable" in err for err in ctx_corrupt.errors),
            "corrupt manifest should surface an unreadable error",
        )
    finally:
        _restore_bytes(manifest_path, backup)
        clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)

    print("OK: missing/corrupt manifest health checks")


if __name__ == "__main__":
    main()
