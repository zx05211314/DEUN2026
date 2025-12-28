from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.utils import fs, resolver
from app.utils.sampling import (
    DEFAULT_MAX_BYTES_MB,
    DEFAULT_SAMPLE_LIMIT,
    DEFAULT_SAMPLE_MODE,
    DEFAULT_SAMPLE_SEED,
    SampleMode,
    sample_json_array,
)
REQUIRED_ARTIFACTS = [
    "items.json",
    "relations.json",
    "semantic_relations.json",
    "timeline.json",
]


def _load_json(path: Path, default: Any) -> Any:
    if not fs.exists(path):
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def _parse_confidence(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        conf = float(value)
    elif isinstance(value, str):
        try:
            conf = float(value.strip())
        except Exception:
            return None
    else:
        return None
    if conf < 0 or conf > 1:
        return None
    return conf


def _parse_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "y"}:
            return True
        if normalized in {"false", "0", "no", "n"}:
            return False
    return None


def _low_confidence_stats(records: List[Dict[str, Any]], threshold: float) -> Tuple[int, int, Optional[float]]:
    total = 0
    low_count = 0
    for row in records:
        if not isinstance(row, dict):
            continue
        total += 1
        low_flag = _parse_bool(row.get("low_confidence"))
        if isinstance(low_flag, bool):
            if low_flag:
                low_count += 1
            continue
        conf = _parse_confidence(row.get("confidence"))
        if conf is not None and conf < threshold:
            low_count += 1
    if total == 0:
        return 0, 0, None
    return low_count, total, low_count / total


def _count_invalid_confidence(records: List[Dict[str, Any]]) -> int:
    invalid = 0
    for row in records:
        if not isinstance(row, dict):
            continue
        if "confidence" in row and _parse_confidence(row.get("confidence")) is None:
            invalid += 1
    return invalid


def _sampling_note(name: str, mode: SampleMode, forced: bool) -> str:
    if forced:
        return f"{name} sampled by {mode} due to size"
    return f"{name} sampled by {mode}"


def _cache_key(limit: int, sample_mode: SampleMode, seed: int) -> str:
    return f"L{limit}__M{sample_mode}__S{seed}"


def per_run_cache_path(book_root: Path, run_id: str, limit: int, sample_mode: SampleMode, seed: int) -> Path:
    reports_dir = resolver.run_reports_dir(book_root, run_id)
    return reports_dir / f"quality__{_cache_key(limit, sample_mode, seed)}.json"


def book_cache_path(book_root: Path, limit: int, sample_mode: SampleMode, seed: int) -> Path:
    out_dir = resolver.quality_dir(book_root)
    return out_dir / f"quality_report__{_cache_key(limit, sample_mode, seed)}.json"


def _resolve_artifact_path(book_root: Path, run_id: str, job: Dict[str, Any], filename: str) -> Path:
    resolved = resolver.resolve_artifact_from_job(book_root, run_id, job, filename)
    if resolved:
        return resolved
    return resolver.run_artifacts_dir(book_root, run_id) / filename


def _artifact_stats_from_job(job: Dict[str, Any], filename: str) -> Dict[str, Any] | None:
    artifacts = job.get("artifacts") if isinstance(job.get("artifacts"), list) else []
    stem = Path(filename).stem
    for entry in artifacts:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        entry_filename = entry.get("filename")
        path = entry.get("path") or ""
        book_relpath = entry.get("book_relpath") or ""
        run_relpath = entry.get("run_relpath") or ""
        matches = (
            name == stem
            or entry_filename == filename
            or str(path).endswith(filename)
            or str(book_relpath).endswith(filename)
            or str(run_relpath).endswith(filename)
        )
        if matches:
            stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
            low_n = entry.get("low_confidence_n", stats.get("low_confidence_n"))
            threshold = entry.get("low_confidence_threshold", stats.get("low_confidence_threshold"))
            low_rate = entry.get("low_confidence_rate", stats.get("low_confidence_rate"))
            return {
                "n": entry.get("n"),
                "low_confidence_n": low_n,
                "low_confidence_rate": low_rate,
                "threshold": threshold,
                "source": "job",
            }
    return None


def _artifact_stats_from_metadata(metadata: Dict[str, Any], run_id: str, filename: str) -> Dict[str, Any] | None:
    if not isinstance(metadata, dict):
        return None
    if metadata.get("run_id") and str(metadata.get("run_id")) != str(run_id):
        return None
    artifacts = metadata.get("artifacts") if isinstance(metadata.get("artifacts"), dict) else {}
    stem = Path(filename).stem
    entry = artifacts.get(stem)
    if not isinstance(entry, dict):
        return None
    stats = entry.get("stats") if isinstance(entry.get("stats"), dict) else {}
    threshold = entry.get("low_confidence_threshold", stats.get("low_confidence_threshold"))
    if threshold is None:
        threshold = metadata.get("low_confidence_threshold")
    return {
        "n": entry.get("n"),
        "low_confidence_n": entry.get("low_confidence_n", stats.get("low_confidence_n")),
        "low_confidence_rate": entry.get("low_confidence_rate", stats.get("low_confidence_rate")),
        "threshold": threshold,
        "source": "metadata",
    }


def _resolve_artifact_stats(
    book_root: Path,
    run_id: str,
    filename: str,
    *,
    threshold: float,
    job: Dict[str, Any],
    metadata: Dict[str, Any],
    limit: int,
    sample_mode: SampleMode,
    seed: int,
    max_bytes_mb: int | None,
) -> tuple[Dict[str, Any], Dict[str, Any], int, List[str]]:
    notes: List[str] = []
    stats = _artifact_stats_from_job(job, filename) or _artifact_stats_from_metadata(metadata, run_id, filename)
    total_known = stats.get("n") if stats else None
    low_known = stats.get("low_confidence_n") if stats else None
    threshold_used = stats.get("threshold") if stats and stats.get("threshold") is not None else threshold

    if total_known is not None and low_known is not None:
        low_rate = (low_known / total_known) if total_known else None
        sampling_info = {
            "total_seen": total_known,
            "sampled_n": total_known,
            "sampled": False,
            "source": stats.get("source", "job") if stats else "job",
        }
        artifact_stats = {
            "n": total_known,
            "low_confidence_n": low_known,
            "low_confidence_rate": low_rate,
        }
        return artifact_stats, sampling_info, 0, notes

    sample, sample_info = sample_json_array(
        _resolve_artifact_path(book_root, run_id, job, filename),
        limit=limit,
        mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    low_n, total_n, low_rate = _low_confidence_stats(
        sample if isinstance(sample, list) else [], threshold_used
    )
    warnings = _count_invalid_confidence(sample if isinstance(sample, list) else [])

    total_seen = total_known if total_known is not None else sample_info.get("total_seen", total_n)
    sampled_n = len(sample) if isinstance(sample, list) else 0
    sampled = sampled_n < (total_seen or 0) if total_seen else sampled_n > 0
    if sampled:
        notes.append(_sampling_note(Path(filename).stem, sample_mode, bool(sample_info.get("forced_by_size"))))

    sampling_info = {
        "total_seen": total_seen,
        "sampled_n": sampled_n,
        "sampled": sampled,
        "source": "sample",
    }
    artifact_stats = {
        "n": total_seen,
        "low_confidence_n": low_n,
        "low_confidence_rate": low_rate,
    }
    return artifact_stats, sampling_info, warnings, notes


def _load_job(book_root: Path, run_id: str) -> Dict[str, Any]:
    manifest_path = resolver.run_manifest_path(book_root, run_id)
    if not fs.exists(manifest_path):
        raise FileNotFoundError(f"run_manifest.json not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"run_manifest.json is not a dict: {manifest_path}")
    return data


def _compute_completeness(status: str, missing_required: int) -> int:
    if status == "failed":
        return 0
    if missing_required <= 0:
        return 40
    if missing_required == 1:
        return 30
    if missing_required == 2:
        return 20
    return 10


def _compute_confidence_health(low_rate: Optional[float]) -> int:
    if low_rate is None:
        return 0
    if low_rate <= 0.05:
        return 30
    if low_rate <= 0.10:
        return 24
    if low_rate <= 0.20:
        return 18
    if low_rate <= 0.40:
        return 10
    return 0


def _compute_warning_score(warnings: int) -> int:
    return max(0, 20 - (2 * warnings))


def _normalize_error_type(value: Any) -> str:
    if value is None:
        return ""
    norm = str(value).strip().upper()
    if norm.endswith("_ERROR"):
        norm = norm[: -len("_ERROR")]
    return norm


def _compute_error_score(errors: List[Dict[str, Any]]) -> int:
    penalty = 0
    for err in errors:
        err_type = _normalize_error_type(err.get("type"))
        if err_type == "SYSTEM":
            penalty += 5
        elif err_type in {"INFERENCE", "DATA"}:
            penalty += 3
        else:
            penalty += 2
    return max(0, 10 - penalty)


def compute_quality(
    book_root: Path,
    run_id: str,
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    sample_mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
) -> Dict[str, Any]:
    job = _load_job(book_root, run_id)
    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    threshold = params.get("low_confidence_threshold", 0.5)
    try:
        threshold = float(threshold)
    except Exception:
        threshold = 0.5
    errors = job.get("errors") if isinstance(job.get("errors"), list) else []

    missing_required_files: List[str]
    if isinstance(job.get("missing_required"), list):
        missing_required_files = [name for name in job.get("missing_required") if isinstance(name, str)]
    else:
        missing_required_files = [
            name
            for name in REQUIRED_ARTIFACTS
            if not fs.exists(_resolve_artifact_path(book_root, run_id, job, name))
        ]
    missing_required = len(missing_required_files)
    status = job.get("status") or "unknown"

    metadata = _load_json(resolver.run_metadata_path(book_root, run_id), {})
    sem_stats, sem_sampling, sem_warnings, sem_notes = _resolve_artifact_stats(
        book_root,
        run_id,
        "semantic_relations.json",
        threshold=threshold,
        job=job,
        metadata=metadata if isinstance(metadata, dict) else {},
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    tl_stats, tl_sampling, tl_warnings, tl_notes = _resolve_artifact_stats(
        book_root,
        run_id,
        "timeline.json",
        threshold=threshold,
        job=job,
        metadata=metadata if isinstance(metadata, dict) else {},
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )

    warnings = sem_warnings + tl_warnings
    low_rate = sem_stats.get("low_confidence_rate")
    low_n = sem_stats.get("low_confidence_n")
    if low_rate is None:
        low_rate = tl_stats.get("low_confidence_rate")
        low_n = tl_stats.get("low_confidence_n")

    completeness = _compute_completeness(status, missing_required)
    confidence_health = _compute_confidence_health(low_rate)
    warning_score = _compute_warning_score(warnings)
    error_score = _compute_error_score(errors)

    score = max(0, min(100, completeness + confidence_health + warning_score + error_score))
    report = {
        "run_id": run_id,
        "status": status,
        "pipeline_version": job.get("pipeline_version"),
        "score": score,
        "breakdown": {
            "completeness": completeness,
            "confidence_health": confidence_health,
            "warnings": warning_score,
            "errors": error_score,
        },
        "metrics": {
            "low_confidence_rate": low_rate,
            "low_confidence_n": low_n,
            "timeline_n": tl_stats.get("n"),
            "semantic_relations_n": sem_stats.get("n"),
            "warnings_count": warnings,
            "errors_count": len(errors),
            "missing_required": missing_required,
            "missing_required_files": missing_required_files,
        },
        "sampling": {
            "limit": limit,
            "mode": sample_mode,
            "seed": seed,
            "max_bytes_mb": max_bytes_mb,
            "artifacts": {
                "semantic_relations": sem_sampling,
                "timeline": tl_sampling,
            },
        },
        "notes": sem_notes + tl_notes,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    return report


def _write_quality_cache(
    book_root: Path,
    run_id: str,
    report: Dict[str, Any],
    *,
    limit: int,
    sample_mode: SampleMode,
    seed: int,
) -> Path:
    out_path = per_run_cache_path(book_root, run_id, limit, sample_mode, seed)
    _atomic_write_json(out_path, report)
    return out_path


def _write_book_cache(
    book_root: Path,
    payload: Dict[str, Any],
    *,
    limit: int,
    sample_mode: SampleMode,
    seed: int,
) -> Path:
    out_path = book_cache_path(book_root, limit, sample_mode, seed)
    _atomic_write_json(out_path, payload)
    return out_path


def load_or_compute_quality(
    book_root: Path,
    run_id: str,
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    sample_mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
    cache: bool = True,
    force: bool = False,
) -> tuple[Dict[str, Any], bool]:
    cache_path = per_run_cache_path(book_root, run_id, limit, sample_mode, seed)
    if cache and not force and fs.exists(cache_path):
        report = _load_json(cache_path, {})
        if isinstance(report, dict) and report:
            report.setdefault("cache", {})
            report["cache"]["cache_hit"] = True
            report["cache"].setdefault("key", cache_path.name)
            return report, True

    report = compute_quality(
        book_root,
        run_id,
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    report["cache"] = {
        "key": cache_path.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cache_hit": False,
    }
    if cache:
        _write_quality_cache(
            book_root,
            run_id,
            report,
            limit=limit,
            sample_mode=sample_mode,
            seed=seed,
        )
    return report, False


def load_or_compute_book_report(
    book_root: Path,
    run_ids: List[str],
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    sample_mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
    cache: bool = True,
    force: bool = False,
) -> tuple[Dict[str, Any], bool]:
    cache_path = book_cache_path(book_root, limit, sample_mode, seed)
    if cache and not force and fs.exists(cache_path):
        report = _load_json(cache_path, {})
        if isinstance(report, dict) and report:
            report.setdefault("cache", {})
            report["cache"]["cache_hit"] = True
            report["cache"].setdefault("key", cache_path.name)
            return report, True

    reports: List[Dict[str, Any]] = []
    sampling_artifacts = {
        "semantic_relations": {"sampled_runs": 0, "sampled_n": 0, "sampled": False},
        "timeline": {"sampled_runs": 0, "sampled_n": 0, "sampled": False},
    }
    for run_id in run_ids:
        report, _ = load_or_compute_quality(
            book_root,
            run_id,
            limit=limit,
            sample_mode=sample_mode,
            seed=seed,
            max_bytes_mb=max_bytes_mb,
            cache=cache,
            force=force,
        )
        reports.append(report)
        sampling = report.get("sampling") if isinstance(report, dict) else {}
        artifacts = sampling.get("artifacts") if isinstance(sampling, dict) else {}
        for key in ("semantic_relations", "timeline"):
            entry = artifacts.get(key)
            if not isinstance(entry, dict):
                continue
            if entry.get("sampled"):
                sampling_artifacts[key]["sampled_runs"] += 1
                sampling_artifacts[key]["sampled"] = True
            sampled_n = entry.get("sampled_n")
            if isinstance(sampled_n, int):
                sampling_artifacts[key]["sampled_n"] += sampled_n

    payload = {
        "book": book_root.name,
        "runs": reports,
        "sampling": {
            "limit": limit,
            "mode": sample_mode,
            "seed": seed,
            "max_bytes_mb": max_bytes_mb,
            "artifacts": sampling_artifacts,
        },
        "cache": {
            "key": cache_path.name,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "cache_hit": False,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    if cache:
        _write_book_cache(
            book_root,
            payload,
            limit=limit,
            sample_mode=sample_mode,
            seed=seed,
        )
    return payload, False


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate quality reports for pipeline runs.")
    parser.add_argument("--book", required=True, help="Book name under output/<book>")
    parser.add_argument("--run-id", default=None, help="Specific run id to score")
    parser.add_argument("--all", action="store_true", help="Score all runs for the book")
    parser.add_argument("--limit", type=int, default=DEFAULT_SAMPLE_LIMIT, help="Max records per artifact")
    parser.add_argument(
        "--sample-mode",
        choices=["head", "stride", "reservoir"],
        default=DEFAULT_SAMPLE_MODE,
        help="Sampling strategy",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SAMPLE_SEED, help="Random seed for sampling")
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES_MB, help="Force sampling above MB")
    parser.add_argument("--force", action="store_true", help="Ignore cache and recompute")
    parser.add_argument("--cache", action="store_true", default=True, help="Write/read cache")
    parser.add_argument("--no-cache", dest="cache", action="store_false", help="Disable cache usage")
    args = parser.parse_args()

    book_root = resolver.book_dir(Path("output"), args.book)
    if not fs.exists(book_root):
        raise SystemExit(f"book output not found: {book_root}")

    if args.run_id:
        report, cache_hit = load_or_compute_quality(
            book_root,
            args.run_id,
            limit=args.limit,
            sample_mode=args.sample_mode,
            seed=args.seed,
            max_bytes_mb=args.max_bytes,
            cache=args.cache,
            force=args.force,
        )
        out_path = per_run_cache_path(book_root, args.run_id, args.limit, args.sample_mode, args.seed)
        print(f"cache_hit={str(cache_hit).lower()}")
        print(f"Wrote quality report: {out_path}")
        return 0

    if not args.all:
        raise SystemExit("use --run-id or --all")

    runs_dir = resolver.runs_dir(book_root)
    run_ids: List[str] = []
    if fs.exists(runs_dir):
        for run_dir in sorted(runs_dir.iterdir()):
            if not fs.is_dir(run_dir):
                continue
            run_ids.append(run_dir.name)

    report, cache_hit = load_or_compute_book_report(
        book_root,
        run_ids,
        limit=args.limit,
        sample_mode=args.sample_mode,
        seed=args.seed,
        max_bytes_mb=args.max_bytes,
        cache=args.cache,
        force=args.force,
    )
    out_path = book_cache_path(book_root, args.limit, args.sample_mode, args.seed)
    print(f"cache_hit={str(cache_hit).lower()}")
    print(f"Wrote book quality report: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
