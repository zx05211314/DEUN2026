from __future__ import annotations

import ast
import json
import sys
import tempfile
from pathlib import Path
from typing import Iterable, List, Set

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import output_contract, resolver


def _extract_string_list(node: ast.AST) -> List[str]:
    if isinstance(node, (ast.List, ast.Tuple)):
        values: List[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                values.append(elt.value)
        return values
    return []


def _extract_stage_outputs(pipeline_path: Path) -> Set[str]:
    source = pipeline_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(pipeline_path))
    outputs: Set[str] = set()

    def _maybe_add(names: Iterable[str]) -> None:
        for name in names:
            if "/.work/" in name or name.startswith(".work/") or "\\.work\\" in name:
                continue
            if not name.endswith(".json"):
                continue
            outputs.add(Path(name).name)

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Name) or func.id != "Stage":
            continue
        if len(node.args) >= 4:
            _maybe_add(_extract_string_list(node.args[3]))
        for kw in node.keywords:
            if kw.arg in {"outputs", "optional_outputs"}:
                _maybe_add(_extract_string_list(kw.value))

    return outputs


def _write_json(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")


def _check_resolver_legacy(tmp_root: Path, contract_files: List[str]) -> List[str]:
    errors: List[str] = []
    book_dir = tmp_root / "output" / "LEGACY_BOOK"
    book_dir.mkdir(parents=True, exist_ok=True)
    for filename in contract_files:
        _write_json(book_dir / filename)
    _write_json(resolver.metadata_summary_path(book_dir))

    resolved = resolver.choose_run(book_dir, prefer="default")
    if resolved.mode != "legacy":
        errors.append(f"legacy mode not detected (mode={resolved.mode})")
    for filename in contract_files:
        path = resolver.resolve_artifact(book_dir, filename)
        if not path or not path.exists():
            errors.append(f"legacy resolve failed for {filename}")
    return errors


def _check_resolver_runs(tmp_root: Path, run_files: List[str], book_files: List[str]) -> List[str]:
    errors: List[str] = []
    book_dir = tmp_root / "output" / "RUNS_BOOK"
    run_id = "RUN_001"
    artifacts_dir = resolver.run_artifacts_dir(book_dir, run_id)
    for filename in run_files:
        if filename == "metadata.json":
            continue
        _write_json(artifacts_dir / filename)

    run_meta_path = resolver.run_metadata_path(book_dir, run_id)
    _write_json(run_meta_path)

    summary_payload = {"book": "RUNS_BOOK", "latest_run_id": run_id, "default_run_id": run_id, "runs": []}
    resolver.metadata_summary_path(book_dir).parent.mkdir(parents=True, exist_ok=True)
    resolver.metadata_summary_path(book_dir).write_text(json.dumps(summary_payload), encoding="utf-8")

    run_manifest = resolver.run_manifest_path(book_dir, run_id)
    run_manifest.parent.mkdir(parents=True, exist_ok=True)
    run_manifest.write_text(json.dumps({"run_id": run_id, "status": "completed"}), encoding="utf-8")

    resolved = resolver.choose_run(book_dir, prefer="default")
    if resolved.mode != "runs":
        errors.append(f"runs mode not detected (mode={resolved.mode})")
    for filename in run_files + book_files:
        path = resolver.resolve_artifact(book_dir, filename)
        if not path or not path.exists():
            errors.append(f"runs resolve failed for {filename}")
        if filename in run_files:
            path_by_id = resolver.resolve_artifact(book_dir, filename, run_id=run_id)
            if not path_by_id or not path_by_id.exists():
                errors.append(f"runs resolve failed for {filename} with run_id")
    return errors


def main() -> None:
    pipeline_path = Path(__file__).resolve().parent / "run_pipeline.py"
    stage_outputs = _extract_stage_outputs(pipeline_path)
    run_files = sorted(output_contract.RUN_ARTIFACTS.values())
    book_files = sorted(output_contract.BOOK_LEVEL_ARTIFACTS.values())

    missing = sorted(set(run_files) - stage_outputs)
    extra = sorted(stage_outputs - set(run_files) - {"manifest.json"})

    errors: List[str] = []
    if missing:
        errors.append("missing outputs in pipeline stages: " + ", ".join(missing))
    warnings: List[str] = []
    if extra:
        warnings.append("outputs not covered by contract: " + ", ".join(extra))

    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        legacy_files = sorted(output_contract.LEGACY_REQUIRED_ARTIFACTS.values())
        errors.extend(_check_resolver_legacy(tmp_root, legacy_files))
        errors.extend(_check_resolver_runs(tmp_root, run_files, book_files))

    if errors:
        print("[smoke_check] FAILED")
        for err in errors:
            print(f"- {err}")
        raise SystemExit(1)
    if warnings:
        print("[smoke_check] WARN")
        for warn in warnings:
            print(f"- {warn}")
    print("[smoke_check] OK")


if __name__ == "__main__":
    main()
