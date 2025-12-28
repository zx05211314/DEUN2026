from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils.run_ids import sanitize_run_id
from scripts.run_pipeline import run_pipeline
from app.utils import fs, resolver


def _load_json(path: Path) -> Dict[str, Any]:
    if not fs.exists(path):
        raise FileNotFoundError(str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"job.json is not a dict: {path}")
    return data


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _resolve_input_path(input_info: Dict[str, Any], run_dir: Path) -> Optional[Path]:
    snapshot_path = input_info.get("snapshot_path")
    if snapshot_path:
        return run_dir / str(snapshot_path)
    raw_path = input_info.get("path")
    if not raw_path:
        return None
    candidate = Path(str(raw_path))
    if not candidate.is_absolute() and not candidate.drive:
        candidate = ROOT / candidate
    return candidate


def _build_run_id() -> str:
    now = datetime.now(timezone.utc)
    raw = f"{now.strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
    return sanitize_run_id(raw) or raw


def _extract_flags(params: Dict[str, Any]) -> Dict[str, Any]:
    flags = params.get("flags")
    if not isinstance(flags, dict):
        flags = {}
    if "low_confidence_threshold" not in flags and params.get("low_confidence_threshold") is not None:
        flags["low_confidence_threshold"] = params.get("low_confidence_threshold")
    return dict(flags)


def main() -> int:
    parser = argparse.ArgumentParser(description="Replay a pipeline run using its job.json manifest.")
    parser.add_argument("--book", required=True, help="Book name under output/<book>")
    parser.add_argument("--run-id", required=True, help="Run id to replay")
    parser.add_argument("--new-run-id", default=None, help="Optional run id for the replay run")
    parser.add_argument("--allow-mismatch", action="store_true", help="Allow input hash mismatch")
    args = parser.parse_args()

    book_root = resolver.book_dir(ROOT / "output", args.book)
    run_dir = resolver.run_dir(book_root, args.run_id)
    job_path = resolver.run_job_path(book_root, args.run_id)
    if not fs.exists(job_path):
        raise SystemExit(f"job.json not found: {job_path}")

    job = _load_json(job_path)
    input_info = job.get("input") if isinstance(job.get("input"), dict) else {}
    input_path = _resolve_input_path(input_info, run_dir)
    if not input_path or not fs.exists(input_path):
        raise SystemExit("input path missing; unable to replay")

    expected_hash = input_info.get("sha256")
    if isinstance(expected_hash, str) and expected_hash.startswith("sha256:"):
        expected_hash = expected_hash.split(":", 1)[1]
    actual_hash = _hash_file(input_path)
    mismatch = bool(expected_hash and expected_hash != actual_hash)
    mismatch_reason = "sha256_mismatch" if mismatch else None
    if mismatch and not args.allow_mismatch:
        raise SystemExit("input hash mismatch; use --allow-mismatch to replay anyway")

    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    flags = _extract_flags(params)
    new_run_id = args.new_run_id or _build_run_id()

    run_pipeline(
        book_name=args.book,
        novel_path=str(input_path),
        limit_chapters=params.get("limit_chapters"),
        limit_sentences=params.get("limit_sentences"),
        stages=params.get("stages"),
        from_stage=params.get("from_stage"),
        to_stage=params.get("to_stage"),
        resume=bool(params.get("resume")),
        no_cache=bool(params.get("no_cache")),
        force_stages=params.get("force_stages"),
        invalidate_stages=params.get("invalidate_stages"),
        flags=flags,
        run_id_override=new_run_id,
        replay_of=args.run_id,
        replay_policy="allow_mismatch" if args.allow_mismatch else "strict",
        input_hash_mismatch=mismatch,
        mismatch_reason=mismatch_reason,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
