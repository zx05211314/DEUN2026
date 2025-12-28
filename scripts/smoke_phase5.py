from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import output_contract, resolver
from app.utils.normalize import NORMALIZATION_VERSION
from app.utils.ui_context import load_ui_context
from scripts.clean_output import clean_book_output


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=True, indent=2), encoding="utf-8")


def _manifest_meta(path: Path) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    meta["mtime"] = int(path.stat().st_mtime)
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    meta["sha256"] = f"sha256:{digest.hexdigest()}"
    return meta


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _write_run_manifest(book_root: Path, run_id: str) -> Path:
    manifest = {
        "run_id": run_id,
        "status": "completed",
        "pipeline_version": "smoke",
        "inputs_fingerprint_components": {
            "contract_version": output_contract.CONTRACT_VERSION,
            "normalization_version": NORMALIZATION_VERSION,
        },
    }
    path = resolver.run_manifest_path(book_root, run_id)
    _write_json(path, manifest)
    return path


def _write_run_metadata(book_root: Path, run_id: str, manifest_meta: Dict[str, Any]) -> None:
    payload = {
        "book": book_root.name,
        "run_id": run_id,
        "status": "completed",
        "pipeline_version": "smoke",
        "contract_version": output_contract.CONTRACT_VERSION,
        "normalization_version": NORMALIZATION_VERSION,
        "inputs_fingerprint": {},
        "inputs_fingerprint_components": {
            "contract_version": output_contract.CONTRACT_VERSION,
            "normalization_version": NORMALIZATION_VERSION,
        },
        "applied_limits": {"limit_chapters": None, "limit_sentences": None},
        "artifacts_present": [],
        "artifacts_missing": [],
        "run_warnings": [],
        "run_errors": [],
        "computed_from_manifest": manifest_meta,
    }
    _write_json(resolver.run_metadata_path(book_root, run_id), payload)


def main() -> None:
    book_name = "SMOKE_PHASE5"
    book_root = clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)
    output_root = ROOT / "output"

    try:
        run_a = "A"
        run_b = "B"

        manifest_a = _write_run_manifest(book_root, run_a)
        manifest_b = _write_run_manifest(book_root, run_b)
        meta_a = _manifest_meta(manifest_a)
        meta_b = _manifest_meta(manifest_b)

        _write_run_metadata(book_root, run_a, meta_a)
        _write_run_metadata(book_root, run_b, meta_b)

        summary = {
            "book": book_root.name,
            "latest_run_id": run_b,
            "runs": [
                {"run_id": run_a, "status": "completed", "inputs_fingerprint": {}},
                {"run_id": run_b, "status": "completed", "inputs_fingerprint": {}},
            ],
        }
        _write_json(resolver.metadata_summary_path(book_root), summary)

        ctx_a = load_ui_context(book_name, optional_run_id=run_a, output_root=output_root)
        _assert(ctx_a.chosen_run_id == run_a, "explicit run_id should be honored")
        _assert(ctx_a.metadata.get("run_id") == run_a, "per-run metadata should match selected run")

        resolver.run_metadata_path(book_root, run_a).unlink(missing_ok=True)
        ctx_missing = load_ui_context(book_name, optional_run_id=run_a, output_root=output_root)
        _assert(ctx_missing.chosen_run_id == run_a, "missing metadata should not change selected run")
        _assert(not ctx_missing.metadata, "missing per-run metadata should load as empty")
        _assert(
            any("Run metadata missing" in warn for warn in ctx_missing.warnings),
            "missing per-run metadata should surface a warning",
        )

        bad_meta = dict(meta_b)
        bad_meta["sha256"] = "sha256:deadbeef"
        _write_run_metadata(book_root, run_b, bad_meta)
        ctx_bad = load_ui_context(book_name, optional_run_id=run_b, output_root=output_root)
        _assert(ctx_bad.chosen_run_id == run_b, "stale metadata should not change selected run")
        _assert(not ctx_bad.metadata_trusted, "stale metadata should be untrusted")
        _assert(
            any("metadata does not match current manifest hash" in warn for warn in ctx_bad.warnings),
            "stale metadata should surface a mismatch warning",
        )
    finally:
        clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)

    print("OK: smoke_phase5")


if __name__ == "__main__":
    main()
