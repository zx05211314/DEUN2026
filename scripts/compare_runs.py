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


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def _semantic_key(record: Dict[str, Any]) -> Optional[Tuple[str, str, str]]:
    source = record.get("source") or record.get("src") or record.get("character") or record.get("speaker")
    target = record.get("target") or record.get("dst") or record.get("item") or record.get("object") or record.get("object_character")
    relation = (
        record.get("relation_type")
        or record.get("verb")
        or record.get("action_type")
        or record.get("mission_type")
        or record.get("relation")
    )
    if not source or not target or not relation:
        return None
    return (_norm(source), _norm(relation), _norm(target))


def _jaccard(set_a: set, set_b: set) -> Optional[float]:
    if not set_a and not set_b:
        return None
    union = set_a | set_b
    if not union:
        return None
    return len(set_a & set_b) / len(union)


def _params_diff(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, List[Any]]:
    diff: Dict[str, List[Any]] = {}
    keys = sorted(set(a.keys()) | set(b.keys()))
    for key in keys:
        if a.get(key) != b.get(key):
            diff[key] = [a.get(key), b.get(key)]
    return diff


def _chapter_key(item: Dict[str, Any]) -> Optional[str]:
    for key in ("chapter_id", "chapter_title", "chapter", "chapter_index"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _load_job(book_root: Path, run_id: str) -> Dict[str, Any]:
    manifest_path = resolver.run_manifest_path(book_root, run_id)
    if not fs.exists(manifest_path):
        raise FileNotFoundError(f"run_manifest.json not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"run_manifest.json is not a dict: {manifest_path}")
    return data


def _sampling_note(name: str, mode: SampleMode, forced: bool) -> str:
    if forced:
        return f"{name} sampled by {mode} due to size"
    return f"{name} sampled by {mode}"


def _resolve_artifact_path(book_root: Path, run_id: str, job: Dict[str, Any], filename: str) -> Path:
    resolved = resolver.resolve_artifact_from_job(book_root, run_id, job, filename)
    if resolved:
        return resolved
    return resolver.run_artifacts_dir(book_root, run_id) / filename


def _load_sampled_artifact(
    book_root: Path,
    run_id: str,
    job: Dict[str, Any],
    filename: str,
    *,
    limit: int,
    sample_mode: SampleMode,
    seed: int,
    max_bytes_mb: int | None,
) -> tuple[list[Any], dict]:
    path = _resolve_artifact_path(book_root, run_id, job, filename)
    return sample_json_array(
        path,
        limit=limit,
        mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )


def cache_path_for_compare(
    book_root: Path,
    run_a: str,
    run_b: str,
    *,
    limit: int,
    sample_mode: SampleMode,
    seed: int,
    by_chapter: bool,
) -> Path:
    out_dir = resolver.comparisons_dir(book_root)
    suffix = "C1" if by_chapter else "C0"
    filename = f"{run_a}__{run_b}__L{limit}__M{sample_mode}__S{seed}__{suffix}.json"
    return out_dir / filename


def compare_runs(
    book_root: Path,
    run_a: str,
    run_b: str,
    *,
    by_chapter: bool = False,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    sample_mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
) -> Dict[str, Any]:
    job_a = _load_job(book_root, run_a)
    job_b = _load_job(book_root, run_b)
    params_a = job_a.get("params") if isinstance(job_a.get("params"), dict) else {}
    params_b = job_b.get("params") if isinstance(job_b.get("params"), dict) else {}
    threshold_a = params_a.get("low_confidence_threshold", 0.5)
    threshold_b = params_b.get("low_confidence_threshold", 0.5)
    try:
        threshold_a = float(threshold_a)
    except Exception:
        threshold_a = 0.5
    try:
        threshold_b = float(threshold_b)
    except Exception:
        threshold_b = 0.5

    sem_a, sem_info_a = _load_sampled_artifact(
        book_root,
        run_a,
        job_a,
        "semantic_relations.json",
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    sem_b, sem_info_b = _load_sampled_artifact(
        book_root,
        run_b,
        job_b,
        "semantic_relations.json",
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    tl_a, tl_info_a = _load_sampled_artifact(
        book_root,
        run_a,
        job_a,
        "timeline.json",
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    tl_b, tl_info_b = _load_sampled_artifact(
        book_root,
        run_b,
        job_b,
        "timeline.json",
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )

    sem_keys_a = {key for row in sem_a if isinstance(row, dict) and (key := _semantic_key(row))}
    sem_keys_b = {key for row in sem_b if isinstance(row, dict) and (key := _semantic_key(row))}
    jaccard = _jaccard(sem_keys_a, sem_keys_b)

    sem_low_a, sem_total_a, sem_rate_a = _low_confidence_stats(
        sem_a if isinstance(sem_a, list) else [], threshold_a
    )
    sem_low_b, sem_total_b, sem_rate_b = _low_confidence_stats(
        sem_b if isinstance(sem_b, list) else [], threshold_b
    )
    tl_low_a, tl_total_a, tl_rate_a = _low_confidence_stats(
        tl_a if isinstance(tl_a, list) else [], threshold_a
    )
    tl_low_b, tl_total_b, tl_rate_b = _low_confidence_stats(
        tl_b if isinstance(tl_b, list) else [], threshold_b
    )

    sampling = {
        "limit": limit,
        "mode": sample_mode,
        "seed": seed,
        "max_bytes_mb": max_bytes_mb,
        "artifacts": {
            "semantic_relations": {
                "run_a": sem_info_a,
                "run_b": sem_info_b,
                "sampled": bool(sem_info_a.get("sampled") or sem_info_b.get("sampled")),
            },
            "timeline": {
                "run_a": tl_info_a,
                "run_b": tl_info_b,
                "sampled": bool(tl_info_a.get("sampled") or tl_info_b.get("sampled")),
            },
        },
    }

    notes: List[str] = []
    if sampling["artifacts"]["semantic_relations"]["sampled"]:
        forced = bool(sem_info_a.get("forced_by_size") or sem_info_b.get("forced_by_size"))
        notes.append(_sampling_note("semantic_relations", sample_mode, forced))
    if sampling["artifacts"]["timeline"]["sampled"]:
        forced = bool(tl_info_a.get("forced_by_size") or tl_info_b.get("forced_by_size"))
        notes.append(_sampling_note("timeline", sample_mode, forced))

    summary = {
        "timeline": {
            "n_a": len(tl_a) if isinstance(tl_a, list) else 0,
            "n_b": len(tl_b) if isinstance(tl_b, list) else 0,
            "delta": (len(tl_b) - len(tl_a)) if isinstance(tl_a, list) and isinstance(tl_b, list) else None,
            "low_rate_a": tl_rate_a,
            "low_rate_b": tl_rate_b,
            "sampled": sampling["artifacts"]["timeline"]["sampled"],
        },
        "semantic_relations": {
            "n_a": len(sem_a) if isinstance(sem_a, list) else 0,
            "n_b": len(sem_b) if isinstance(sem_b, list) else 0,
            "delta": (len(sem_b) - len(sem_a)) if isinstance(sem_a, list) and isinstance(sem_b, list) else None,
            "jaccard": jaccard,
            "intersection_n": len(sem_keys_a & sem_keys_b),
            "union_n": len(sem_keys_a | sem_keys_b),
            "low_rate_a": sem_rate_a,
            "low_rate_b": sem_rate_b,
            "sampled": sampling["artifacts"]["semantic_relations"]["sampled"],
        },
    }

    by_chapter_rows: List[Dict[str, Any]] = []
    if by_chapter:
        chapter_map_a: Dict[str, List[Dict[str, Any]]] = {}
        for row in tl_a if isinstance(tl_a, list) else []:
            key = _chapter_key(row)
            if key:
                chapter_map_a.setdefault(key, []).append(row)
        chapter_map_b: Dict[str, List[Dict[str, Any]]] = {}
        for row in tl_b if isinstance(tl_b, list) else []:
            key = _chapter_key(row)
            if key:
                chapter_map_b.setdefault(key, []).append(row)

        for chapter in sorted(set(chapter_map_a) | set(chapter_map_b)):
            rows_a = chapter_map_a.get(chapter, [])
            rows_b = chapter_map_b.get(chapter, [])
            low_a, total_a, rate_a = _low_confidence_stats(rows_a, threshold_a)
            low_b, total_b, rate_b = _low_confidence_stats(rows_b, threshold_b)
            by_chapter_rows.append(
                {
                    "chapter": chapter,
                    "timeline_n_a": len(rows_a),
                    "timeline_n_b": len(rows_b),
                    "timeline_delta": len(rows_b) - len(rows_a),
                    "low_rate_a": rate_a,
                    "low_rate_b": rate_b,
                }
            )

    report = {
        "book": book_root.name,
        "run_a": {
            "run_id": run_a,
            "pipeline_version": job_a.get("pipeline_version"),
            "started_at": job_a.get("started_at"),
            "params": params_a,
        },
        "run_b": {
            "run_id": run_b,
            "pipeline_version": job_b.get("pipeline_version"),
            "started_at": job_b.get("started_at"),
            "params": params_b,
        },
        "params_diff": _params_diff(params_a, params_b),
        "summary": summary,
        "by_chapter": by_chapter_rows,
        "sampling": sampling,
        "notes": notes,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    return report


def write_report(book_root: Path, run_a: str, run_b: str, report: Dict[str, Any]) -> Path:
    out_dir = resolver.comparisons_dir(book_root)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{run_a}__{run_b}.json"
    _atomic_write_json(out_path, report)
    return out_path


def load_or_compute_compare(
    book_root: Path,
    run_a: str,
    run_b: str,
    *,
    by_chapter: bool = False,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    sample_mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
    cache: bool = True,
    force: bool = False,
) -> tuple[Dict[str, Any], Path, bool]:
    cache_path = cache_path_for_compare(
        book_root,
        run_a,
        run_b,
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        by_chapter=by_chapter,
    )
    if cache and not force and fs.exists(cache_path):
        report = _load_json(cache_path, {})
        if isinstance(report, dict) and report:
            report.setdefault("cache", {})
            report["cache"]["cache_hit"] = True
            report["cache"].setdefault("key", cache_path.name)
            return report, cache_path, True

    report = compare_runs(
        book_root,
        run_a,
        run_b,
        by_chapter=by_chapter,
        limit=limit,
        sample_mode=sample_mode,
        seed=seed,
        max_bytes_mb=max_bytes_mb,
    )
    cache_payload = {
        "key": cache_path.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "cache_hit": False,
    }
    report["cache"] = cache_payload
    if cache:
        _atomic_write_json(cache_path, report)
    return report, cache_path, False


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare artifacts between two runs.")
    parser.add_argument("--book", required=True, help="Book name under output/<book>")
    parser.add_argument("--a", required=True, help="Run id A")
    parser.add_argument("--b", required=True, help="Run id B")
    parser.add_argument("--by-chapter", action="store_true", help="Compare timeline stats by chapter")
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

    report, out_path, cache_hit = load_or_compute_compare(
        book_root,
        args.a,
        args.b,
        by_chapter=args.by_chapter,
        limit=args.limit,
        sample_mode=args.sample_mode,
        seed=args.seed,
        max_bytes_mb=args.max_bytes,
        cache=args.cache,
        force=args.force,
    )
    print(f"cache_hit={str(cache_hit).lower()}")
    print(f"Wrote comparison report: {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
