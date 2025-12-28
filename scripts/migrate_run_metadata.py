from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import output_contract, resolver
from app.utils.normalize import NORMALIZATION_VERSION


def _read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2))
        handle.flush()
        os.fsync(handle.fileno())
    tmp_path.replace(path)


def _manifest_meta(path: Path) -> Dict[str, Any]:
    meta: Dict[str, Any] = {"path": path.name}
    try:
        meta["mtime"] = int(path.stat().st_mtime)
        meta["sha256"] = f"sha256:{_hash_file(path)}"
    except Exception:
        pass
    return meta


def _manifest_entries(run_manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    entries: Dict[str, Dict[str, Any]] = {}
    artifacts = run_manifest.get("artifacts") if isinstance(run_manifest, dict) else None
    if not isinstance(artifacts, list):
        return entries
    for item in artifacts:
        if not isinstance(item, dict):
            continue
        filename = item.get("filename") or item.get("name") or item.get("path")
        if filename:
            entries[str(filename)] = item
    return entries


def _artifact_exists(
    book_root: Path, run_id: str, filename: str, manifest_entries: Dict[str, Dict[str, Any]]
) -> bool:
    entry = manifest_entries.get(filename)
    if entry and "exists" in entry:
        return bool(entry.get("exists"))
    path = resolver.resolve_artifact(book_root, filename, run_id=run_id)
    return bool(path and path.exists())


def _build_metadata_payload(
    book_root: Path,
    run_id: str,
    run_manifest: Dict[str, Any],
    manifest_meta: Dict[str, Any],
) -> Dict[str, Any]:
    required = list(output_contract.REQUIRED_ARTIFACTS.values())
    optional = list(output_contract.OPTIONAL_ARTIFACTS.values())
    manifest_entries = _manifest_entries(run_manifest)

    present_contract: List[str] = []
    missing_required: List[str] = []
    for filename in required + optional:
        exists = _artifact_exists(book_root, run_id, filename, manifest_entries)
        if exists:
            present_contract.append(filename)
        elif filename in required:
            missing_required.append(filename)

    applied_limits = run_manifest.get("applied_limits")
    if not isinstance(applied_limits, dict):
        applied_limits = {"limit_chapters": None, "limit_sentences": None}

    inputs_fingerprint = run_manifest.get("inputs_fingerprint")
    if not isinstance(inputs_fingerprint, dict):
        inputs_fingerprint = {}

    inputs_components = run_manifest.get("inputs_fingerprint_components")
    if not isinstance(inputs_components, dict):
        inputs_components = {}

    return {
        "book": book_root.name,
        "run_id": run_id,
        "status": run_manifest.get("status") or "unknown",
        "pipeline_version": run_manifest.get("pipeline_version") or "unknown",
        "contract_version": output_contract.CONTRACT_VERSION,
        "normalization_version": NORMALIZATION_VERSION,
        "inputs_fingerprint": inputs_fingerprint,
        "inputs_fingerprint_components": inputs_components,
        "applied_limits": applied_limits,
        "required_artifacts": required,
        "missing_required": sorted(missing_required),
        "artifacts_present": sorted(present_contract),
        "artifacts_missing": sorted(missing_required),
        "run_warnings": run_manifest.get("run_warnings") if isinstance(run_manifest.get("run_warnings"), list) else [],
        "run_errors": run_manifest.get("run_errors") if isinstance(run_manifest.get("run_errors"), list) else [],
        "computed_from_manifest": manifest_meta,
    }


def _iter_books(output_root: Path, book: str | None) -> Iterable[Path]:
    if book:
        yield resolver.book_dir(output_root, book)
        return
    for candidate in output_root.iterdir():
        if candidate.is_dir():
            yield candidate


def _iter_runs(book_root: Path, run_id: str | None) -> Iterable[str]:
    if run_id:
        yield run_id
        return
    runs_dir = resolver.runs_dir(book_root)
    if not runs_dir.exists():
        return
    for run_dir in sorted(runs_dir.iterdir()):
        if run_dir.is_dir():
            yield run_dir.name


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild per-run metadata from run manifests.")
    parser.add_argument("--book", type=str, default=None, help="Target book name under output/")
    parser.add_argument("--run-id", type=str, default=None, help="Target run id")
    parser.add_argument("--all", action="store_true", help="Process all books")
    parser.add_argument("--force", action="store_true", help="Overwrite existing per-run metadata")
    args = parser.parse_args()

    if not args.book and not args.all:
        parser.error("use --book or --all")

    output_root = ROOT / "output"
    total = 0
    rebuilt = 0
    skipped = 0
    errors = 0

    for book_root in _iter_books(output_root, args.book):
        for run_id in _iter_runs(book_root, args.run_id):
            total += 1
            run_manifest_path = resolver.run_manifest_path(book_root, run_id)
            if not run_manifest_path.exists():
                print(f"[skip] manifest missing: {book_root.name}/{run_id}")
                skipped += 1
                continue
            run_manifest = _read_json(run_manifest_path)
            if not run_manifest:
                print(f"[skip] manifest unreadable: {book_root.name}/{run_id}")
                skipped += 1
                continue

            metadata_path = resolver.run_metadata_path(book_root, run_id)
            if metadata_path.exists() and not args.force:
                skipped += 1
                continue

            try:
                manifest_meta = _manifest_meta(run_manifest_path)
                payload = _build_metadata_payload(book_root, run_id, run_manifest, manifest_meta)
                _atomic_write_json(metadata_path, payload)
                rebuilt += 1
            except Exception as exc:
                errors += 1
                print(f"[error] {book_root.name}/{run_id}: {exc}")

    print(
        f"done: total={total} rebuilt={rebuilt} skipped={skipped} errors={errors}"
    )
    if errors:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
