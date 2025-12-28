from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.utils import fs, resolver, output_contract

DEFAULT_LOW_CONFIDENCE_THRESHOLD = 0.5
DEFAULT_REQUIRED_ARTIFACTS = list(output_contract.REQUIRED_ARTIFACTS.values())
LEGACY_PIPELINE_VERSION_THRESHOLD = "0.9.0"
NORMALIZATION_VERSION = "2025-12-28"

_ARTIFACT_SPECS = [
    ("items", "items.json"),
    ("relations", "relations.json"),
    ("relations_with_context", "relations_with_context.json"),
    ("inferred_relations", "inferred_relations.json"),
    ("semantic_relations", "semantic_relations.json"),
    ("timeline", "timeline.json"),
]

_SEMANTIC_ALIASES = {
    "source": ["src"],
    "target": ["dst"],
    "confidence": ["conf"],
}

_TIMELINE_ALIASES = {
    "confidence": ["conf"],
}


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


def _parse_version(value: Any) -> Optional[tuple[int, ...]]:
    if not isinstance(value, str) or not value:
        return None
    base = value.split("+", 1)[0]
    parts = base.split(".")
    nums: list[int] = []
    for part in parts:
        if not part.isdigit():
            return None
        nums.append(int(part))
    return tuple(nums)


def _version_lt(value: Any, threshold: str) -> bool:
    version = _parse_version(value)
    target = _parse_version(threshold)
    if version is None or target is None:
        return False
    size = max(len(version), len(target))
    version += (0,) * (size - len(version))
    target += (0,) * (size - len(target))
    return version < target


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


def render_quality_tag(
    confidence: Optional[float],
    low_confidence: Optional[bool],
    threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
) -> str:
    if isinstance(low_confidence, bool):
        return "LOW" if low_confidence else "HIGH"
    if confidence is None:
        return "UNKNOWN"
    return "LOW" if confidence < threshold else "HIGH"


def normalize_confidence(record: Dict[str, Any], threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD) -> None:
    conf = _parse_confidence(record.get("confidence"))
    record["confidence"] = conf
    low_flag = _parse_bool(record.get("low_confidence"))
    if low_flag is None and conf is not None:
        low_flag = conf < threshold
    record["low_confidence"] = low_flag
    record["quality_tag"] = render_quality_tag(conf, low_flag, threshold)


def _apply_aliases(record: Dict[str, Any], mapping: Dict[str, List[str]]) -> None:
    for canonical, aliases in mapping.items():
        if canonical in record and record.get(canonical) not in (None, ""):
            continue
        for alias in aliases:
            if alias in record and record.get(alias) not in (None, ""):
                record[canonical] = record.get(alias)
                break


def normalize_semantic_relations(
    records: Any,
    threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
) -> List[Dict[str, Any]]:
    if not isinstance(records, list):
        return []
    normalized: List[Dict[str, Any]] = []
    for row in records:
        if not isinstance(row, dict):
            continue
        _apply_aliases(row, _SEMANTIC_ALIASES)
        normalize_confidence(row, threshold)
        normalized.append(row)
    return normalized


def normalize_timeline(records: Any, threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD) -> List[Dict[str, Any]]:
    if not isinstance(records, list):
        return []
    normalized: List[Dict[str, Any]] = []
    for row in records:
        if not isinstance(row, dict):
            continue
        _apply_aliases(row, _TIMELINE_ALIASES)
        normalize_confidence(row, threshold)
        normalized.append(row)
    return normalized


def _safe_load_json(path: Path, default):
    if not fs.exists(path):
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _sample_records(records: List[Any], max_samples: int = 2000) -> List[Any]:
    if len(records) <= max_samples:
        return records
    step = max(1, len(records) // max_samples)
    return records[::step][:max_samples]


def _percentile(sorted_vals: List[float], p: float) -> Optional[float]:
    if not sorted_vals:
        return None
    idx = int(round((len(sorted_vals) - 1) * p))
    return sorted_vals[idx]


def _confidence_stats(records: List[Dict[str, Any]], threshold: float) -> Dict[str, Any]:
    low_confidence_n = 0
    for row in records:
        if not isinstance(row, dict):
            continue
        low_flag = _parse_bool(row.get("low_confidence"))
        if isinstance(low_flag, bool):
            if low_flag:
                low_confidence_n += 1
            continue
        conf = _parse_confidence(row.get("confidence"))
        if conf is not None and conf < threshold:
            low_confidence_n += 1

    conf_values: List[float] = []
    for row in _sample_records(records):
        if not isinstance(row, dict):
            continue
        conf = _parse_confidence(row.get("confidence"))
        if conf is not None:
            conf_values.append(conf)
    conf_values.sort()
    confidence = None
    if conf_values:
        confidence = {
            "min": conf_values[0],
            "p50": _percentile(conf_values, 0.5),
            "p90": _percentile(conf_values, 0.9),
            "max": conf_values[-1],
        }

    return {
        "confidence": confidence,
        "low_confidence_n": low_confidence_n,
    }


def _scan_output(
    artifacts_dir: Path,
    required_artifacts: List[str],
    threshold: float,
    *,
    book_root: Path | None = None,
) -> Dict[str, Any]:
    artifacts: Dict[str, Any] = {}
    missing_required: List[str] = []
    for key, filename in _ARTIFACT_SPECS:
        path = artifacts_dir / filename
        display_path = filename
        if book_root is not None:
            try:
                display_path = str(path.relative_to(book_root))
            except Exception:
                display_path = str(path)
        entry: Dict[str, Any] = {
            "path": display_path,
            "exists": fs.is_file(path),
            "n": None,
            "stats": None,
            "confidence": None,
            "low_confidence_n": None,
            "low_confidence_threshold": None,
            "low_confidence_rate": None,
        }
        if entry["exists"]:
            data = _safe_load_json(path, None)
            if isinstance(data, list):
                entry["n"] = len(data)
            elif isinstance(data, dict):
                entry["n"] = len(data)
            elif data is None:
                entry["n"] = 0
            else:
                entry["n"] = 1
            if key in ("semantic_relations", "timeline") and isinstance(data, list):
                stats = _confidence_stats(data, threshold)
                low_n = stats.get("low_confidence_n")
                total = entry["n"] if isinstance(entry.get("n"), int) else None
                low_rate = (low_n / total) if total else None
                stats_payload: Dict[str, Any] = {
                    "low_confidence_n": low_n,
                    "low_confidence_threshold": threshold,
                    "low_confidence_rate": low_rate,
                }
                if stats.get("confidence") is not None:
                    stats_payload["confidence"] = stats["confidence"]
                entry["stats"] = stats_payload
                entry["confidence"] = stats_payload.get("confidence")
                entry["low_confidence_n"] = low_n
                entry["low_confidence_threshold"] = threshold
                entry["low_confidence_rate"] = low_rate
        else:
            if filename in required_artifacts:
                missing_required.append(filename)
        artifacts[key] = entry
    missing_required = sorted(missing_required)

    if missing_required and len(missing_required) == len(required_artifacts):
        status = "failed"
    elif missing_required:
        status = "partial"
    else:
        status = "completed"

    return {
        "artifacts": artifacts,
        "missing_required": missing_required,
        "status": status,
    }


def _allow_legacy(metadata: Dict[str, Any]) -> bool:
    if not isinstance(metadata, dict):
        return False
    if metadata.get("compat_mode"):
        return True
    return _version_lt(metadata.get("pipeline_version"), LEGACY_PIPELINE_VERSION_THRESHOLD)


def resolve_artifacts_dir(book_dir: Path, run_id: Optional[str] = None) -> Path:
    book_root = resolver.resolve_book_dir(book_dir)
    if run_id:
        return resolver.run_artifacts_dir(book_root, str(run_id))
    resolved = resolver.choose_run(book_root, prefer="default")
    if resolved.mode == "runs" and resolved.selected:
        return resolver.run_artifacts_dir(book_root, resolved.selected.run_id)
    return book_root


def load_metadata(
    book_dir: Path,
    *,
    required_artifacts: Optional[List[str]] = None,
    default_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    run_id: Optional[str] = None,
) -> Dict[str, Any]:
    required = list(required_artifacts or DEFAULT_REQUIRED_ARTIFACTS)
    book_root = resolver.resolve_book_dir(book_dir)
    resolved = resolver.resolve_explicit_run(book_root, str(run_id)) if run_id else resolver.choose_run(book_root, prefer="default")
    selected_run_id = resolved.selected.run_id if resolved.selected else None
    metadata: Dict[str, Any] = {}
    metadata_path = None

    if selected_run_id and resolved.mode == "runs":
        metadata_path = resolver.run_metadata_path(book_root, selected_run_id)
    elif resolved.mode == "legacy":
        metadata_path = book_root / "metadata.json"

    if metadata_path:
        raw = _safe_load_json(metadata_path, {})
        metadata = raw if isinstance(raw, dict) else {}

    if resolved.mode == "runs":
        if not metadata:
            return {}
        if selected_run_id and metadata.get("run_id") and str(metadata.get("run_id")) != str(selected_run_id):
            return {}
        metadata.setdefault("book", book_root.name)
        return metadata

    artifacts_dir = book_root
    legacy_mode = _allow_legacy(metadata)
    if legacy_mode:
        required = list(output_contract.LEGACY_REQUIRED_ARTIFACTS.values())
        metadata.setdefault("compat_mode", True)
        warnings = metadata.get("run_warnings")
        if not isinstance(warnings, list):
            warnings = []
        warnings.append("compat_mode enabled: legacy required artifacts in use")
        metadata["run_warnings"] = warnings

    raw_required = metadata.get("required_artifacts")
    if isinstance(raw_required, list) and all(isinstance(x, str) for x in raw_required):
        if not legacy_mode:
            required = list(raw_required)

    threshold = default_threshold
    raw_threshold = metadata.get("low_confidence_threshold")
    parsed_threshold = _parse_confidence(raw_threshold)
    if parsed_threshold is not None:
        threshold = parsed_threshold

    has_new_fields = any(key in metadata for key in ("status", "required_artifacts", "artifacts"))
    needs_scan = not has_new_fields
    if has_new_fields:
        if not isinstance(metadata.get("required_artifacts"), list):
            metadata["required_artifacts"] = required
        if not isinstance(metadata.get("missing_required"), list):
            needs_scan = True
        if not isinstance(metadata.get("artifacts"), dict):
            needs_scan = True
        if "status" not in metadata:
            needs_scan = True

    scan = _scan_output(artifacts_dir, required, threshold, book_root=book_root) if needs_scan else None

    metadata.setdefault("book", book_root.name)
    metadata.setdefault("required_artifacts", required)
    metadata["low_confidence_threshold"] = threshold

    if scan:
        if not isinstance(metadata.get("missing_required"), list):
            metadata["missing_required"] = scan["missing_required"]
        if "status" not in metadata:
            metadata["status"] = scan["status"]
        if not isinstance(metadata.get("artifacts"), dict):
            metadata["artifacts"] = scan["artifacts"]
        else:
            for key, value in scan["artifacts"].items():
                metadata["artifacts"].setdefault(key, value)

    return metadata


def load_metadata_summary(book_dir: Path) -> Dict[str, Any]:
    book_root = resolver.resolve_book_dir(book_dir)
    raw = _safe_load_json(resolver.metadata_summary_path(book_root), {})
    return raw if isinstance(raw, dict) else {}
