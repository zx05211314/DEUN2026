"""Stage-based pipeline with per-book isolation, resume, and manifest generation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import platform
import uuid
import traceback
from importlib import metadata as importlib_metadata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

from app.utils import fs, output_contract, resolver
from app.utils.run_ids import sanitize_run_id as _sanitize_run_id
from app.utils.status import is_success_like
from app.utils import user_lists
from app.utils.progress import init_progress, update_progress, finalize_progress
from app.utils.pipeline_flags import SKIP_FLAG_MAP, SUPPORTED_SKIP_FLAGS
from app.utils.errors import SchemaValidationError, ModelUnavailableError

try:
    from scripts.version import get_pipeline_version
except Exception:
    def get_pipeline_version(root: Path) -> tuple[str, str | None]:
        return ("0.0.0+local", None)


class PipelineCanceled(Exception):
    """Raised when a pipeline run is canceled by an external signal."""


@dataclass
class PipelineContext:
    root: Path
    book_name: str
    novel_path: Path
    book_root: Path
    book_dir: Path
    run_dir: Path
    work_dir: Path
    pipeline_version: str
    git_commit: str | None
    run_id: str
    limit_chapters: Optional[int]
    limit_sentences: Optional[int]
    flags: Dict[str, Any] = field(default_factory=dict)
    input_snapshot_path: Optional[Path] = None
    replay_of: Optional[str] = None
    replay_policy: Optional[str] = None
    input_hash_mismatch: Optional[bool] = None
    input_mismatch_reason: Optional[str] = None
    job_id: Optional[int] = None
    progress_callback: Optional[Callable[[str, int], None]] = None
    list_whitelist: Dict[str, Any] = field(default_factory=dict)
    list_blacklist: Dict[str, Any] = field(default_factory=dict)
    lists_used: bool = False
    lists_changed: bool = False
    lists_applied_artifacts: set[str] = field(default_factory=set)
    lists_cache_invalidations: Dict[str, str] = field(default_factory=dict)
    input_fingerprint: Dict[str, Any] = field(default_factory=dict)
    inputs_fingerprint: Dict[str, Any] = field(default_factory=dict)
    inputs_fingerprint_components: Dict[str, Any] = field(default_factory=dict)
    run_warnings: List[Dict[str, Any]] = field(default_factory=list)
    run_errors: List[Dict[str, Any]] = field(default_factory=list)
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    stages_run: List[str] = field(default_factory=list)
    stage_cache: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    enabled_stages: List[str] = field(default_factory=list)
    skipped_stages: List[str] = field(default_factory=list)
    paths: PipelinePaths | None = None

    def update_progress(self, msg: str, pct: int) -> None:
        if self.progress_callback:
            try:
                self.progress_callback(msg, pct)
            except Exception:
                pass


@dataclass(frozen=True)
class PipelinePaths:
    ctx: PipelineContext
    input_dir: Path

    def artifact(self, name: str | Path) -> Path:
        if isinstance(name, Path):
            return name
        filename = output_contract.ALL_ARTIFACTS.get(name, name)
        return _resolve_path(self.ctx, filename)

    def work(self, stage_id: str, filename: str) -> Path:
        return self.ctx.work_dir / stage_id / filename

    def input(self, filename: str) -> Path:
        return self.input_dir / filename

    def run_file(self, filename: str) -> Path:
        return _resolve_path(self.ctx, filename)


@dataclass
class Stage:
    id: str
    name: str
    inputs: List[str]
    outputs: List[str]
    on_missing_input: str = "fail"
    optional_inputs: List[str] = field(default_factory=list)
    optional_outputs: List[str] = field(default_factory=list)
    func: Optional[Callable[[PipelineContext], List[str]]] = None
    optional: bool = False

    def done_path(self, ctx: PipelineContext) -> Path:
        stage_dir = ctx.work_dir / self.id
        stage_dir.mkdir(parents=True, exist_ok=True)
        return stage_dir / ".done"

    def is_done(self, ctx: PipelineContext) -> bool:
        return fs.exists(self.done_path(ctx))

    def write_done(self, ctx: PipelineContext, payload: Dict[str, Any]) -> None:
        self.done_path(ctx).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _hash_canonical(data: Any) -> str:
    payload = json.dumps(data, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    digest = hashlib.sha256()
    digest.update(payload.encode("utf-8"))
    return digest.hexdigest()


def _hash_payload(data: Any) -> str:
    return _hash_canonical(data)


RUNS_DIRNAME = "_runs"
RUN_ARTIFACTS_DIRNAME = "artifacts"
RUN_INPUTS_DIRNAME = "inputs"
ERROR_SYSTEM = "SYSTEM"
ERROR_DATA = "DATA"
ERROR_INFERENCE = "INFERENCE"
ERROR_SCHEMA = "SCHEMA"
ERROR_UNKNOWN = "UNKNOWN"
INFERENCE_STAGE_IDS = {"40_inference", "50_semantic"}
ROOT_LEVEL_OUTPUTS = {"metadata_summary.json"}
RUN_LEVEL_OUTPUTS = {"manifest.json", "metadata.json"}
PRESET_MVP_LIMIT_CHAPTERS = 50
PRESET_MVP_LIMIT_SENTENCES = 5000

def sanitize_run_id(raw: str | None) -> str:
    return _sanitize_run_id(raw)


def _build_default_run_id(ts: datetime) -> str:
    suffix = uuid.uuid4().hex[:6]
    return f"{ts.strftime('%Y%m%dT%H%M%SZ')}_{suffix}"


def _low_confidence_threshold(flags: Dict[str, Any]) -> float:
    value = flags.get("low_confidence_threshold", 0.5)
    try:
        value = float(value)
    except Exception:
        value = 0.5
    if value < 0 or value > 1:
        return 0.5
    return value


def _atomic_write_json(path: Path, data: Any, *, fsync: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, ensure_ascii=False, indent=2))
        handle.flush()
        if fsync:
            os.fsync(handle.fileno())
    tmp_path.replace(path)


def _read_json(path: Path, default: Any) -> Any:
    if not fs.exists(path):
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _mark_list_artifact(ctx: PipelineContext, name: str) -> None:
    try:
        path = ctx.paths.artifact(name) if ctx.paths else _resolve_path(ctx, name)
        if fs.exists(path):
            ctx.lists_applied_artifacts.add(str(name))
    except Exception:
        pass


def _apply_lists_for_stage(
    stage_id: str,
    ctx: PipelineContext,
    list_whitelist: Dict[str, Any],
    list_blacklist: Dict[str, Any],
) -> tuple[List[str], List[str]]:
    warnings: List[str] = []
    errors: List[str] = []
    if not (user_lists.lists_used(list_whitelist) or user_lists.lists_used(list_blacklist)):
        return warnings, errors

    def _artifact(name: str) -> Path:
        return ctx.paths.artifact(name) if ctx.paths else _resolve_path(ctx, name)

    def _record(kind: str, message: str, hint: str | None = None) -> None:
        if kind == "error":
            errors.append(message)
        else:
            warnings.append(message)
        _record_run_issue(ctx, kind=kind, message=message, stage=stage_id, hint=hint)

    def _load_json_list(path: Path) -> tuple[Optional[List[Any]], Optional[str]]:
        if not fs.exists(path):
            return None, "missing"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return None, f"invalid_json: {exc}"
        if not isinstance(data, list):
            return None, f"expected_list: {type(data).__name__}"
        return data, None

    if stage_id == "10_items":
        path = _artifact("items")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"items list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_items(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["items"])
    elif stage_id == "20_relations":
        path = _artifact("relations")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"relations list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_relations(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["relations"])
    elif stage_id == "30_context":
        path = _artifact("relations_with_context")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"context list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_relations(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["relations_with_context"])
    elif stage_id == "40_inference":
        path = _artifact("inferred_relations")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"inference list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_relations(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["inferred_relations"])
    elif stage_id == "50_semantic":
        semantic_path = _artifact("semantic_relations")
        data, err = _load_json_list(semantic_path)
        if err:
            _record("warning" if err == "missing" else "error", f"semantic list apply failed: {semantic_path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_relations(data, list_whitelist, list_blacklist)
            _write_json(semantic_path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["semantic_relations"])
            summary_path = _artifact("speaker_summary")
            if fs.is_file(summary_path):
                try:
                    from modules import semantic_summary

                    summary = semantic_summary.summarize_by_speaker(updated, min_conf=0.6, top_n=5)
                    _write_json(summary_path, summary)
                    _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["speaker_summary"])
                except Exception as exc:
                    _record("warning", f"speaker_summary list refresh failed: {exc}")
    elif stage_id == "60_timeline":
        path = _artifact("timeline_base.json")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"timeline list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_timeline(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, "timeline_base.json")
    elif stage_id == "70_mission_timeline":
        path = _artifact("mission_timeline")
        data, err = _load_json_list(path)
        if err:
            _record("warning" if err == "missing" else "error", f"mission timeline list apply failed: {path} ({err})")
        elif isinstance(data, list):
            updated = user_lists.apply_lists_to_timeline(data, list_whitelist, list_blacklist)
            _write_json(path, updated)
            _mark_list_artifact(ctx, output_contract.ALL_ARTIFACTS["mission_timeline"])

    return warnings, errors

def _safe_relpath(base: Path, target: Path) -> str:
    try:
        return str(target.relative_to(base))
    except Exception:
        try:
            return os.path.relpath(str(target), str(base))
        except Exception:
            return str(target)


def _relpath_or_none(target: Path, base: Path) -> Optional[str]:
    try:
        return str(target.relative_to(base))
    except Exception:
        return None


def _is_schema_error(exc: Exception) -> bool:
    exc_type = type(exc)
    name = exc_type.__name__.lower()
    module = getattr(exc_type, "__module__", "")
    if module.startswith("jsonschema"):
        return True
    if name in {"validationerror", "schemaerror", "schemavalidationerror"}:
        return True
    if "schema" in name and "error" in name:
        return True
    if hasattr(exc, "schema_errors"):
        return True
    return False


def _classify_exception(exc: Exception, stage_id: str | None = None) -> str:
    if isinstance(exc, ModelUnavailableError):
        return ERROR_INFERENCE
    if isinstance(exc, (FileNotFoundError, PermissionError, OSError, MemoryError)):
        return ERROR_SYSTEM
    if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError)):
        return ERROR_DATA
    if isinstance(exc, SchemaValidationError):
        return ERROR_SCHEMA
    if _is_schema_error(exc):
        return ERROR_SCHEMA
    if stage_id in INFERENCE_STAGE_IDS and isinstance(exc, (KeyError, TypeError, ValueError)):
        return ERROR_INFERENCE
    return ERROR_UNKNOWN


def _classify_error_code(exc: Exception) -> str:
    if isinstance(exc, ModelUnavailableError):
        return "MODEL_UNAVAILABLE"
    if isinstance(exc, FileNotFoundError):
        return "MISSING_INPUT"
    if isinstance(exc, (SchemaValidationError, json.JSONDecodeError)) or _is_schema_error(exc):
        return "SCHEMA_ERROR"
    if isinstance(exc, (PermissionError, OSError)):
        return "IO_ERROR"
    return "STAGE_FAILED"


def _error_hint(error_code: str, stage_id: str | None, message: str, exc: Exception | None = None) -> str:
    if isinstance(exc, json.JSONDecodeError):
        return "Invalid JSON (parse error). Fix the file or regenerate the artifact."
    if error_code == "MISSING_INPUT":
        if stage_id == "00_ingest" or "novel" in message.lower():
            return "Input novel not found. Set --novel-path or place the file under novels/."
        return "Required input is missing. Provide the file or disable the stage."
    if error_code == "SCHEMA_ERROR":
        return "Input JSON schema mismatch. Fix the file format or regenerate the artifact."
    if error_code == "MODEL_UNAVAILABLE":
        return "Model unavailable. Download the model or disable zero-shot features."
    if error_code == "IO_ERROR":
        return "Filesystem error. Check path permissions and available disk space."
    return "Stage failed. Check logs for details and retry."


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
        low_flag = row.get("low_confidence")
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


def _job_run_dir(ctx: PipelineContext) -> Path:
    return ctx.run_dir


def _job_manifest_path(ctx: PipelineContext) -> Path:
    return _job_run_dir(ctx) / "job.json"


def _run_manifest_path(ctx: PipelineContext) -> Path:
    return _job_run_dir(ctx) / "run_manifest.json"


def _run_metadata_path(ctx: PipelineContext) -> Path:
    return _job_run_dir(ctx) / "metadata.json"


def _input_fingerprint(input_path: Path, root: Path) -> Dict[str, Any]:
    info: Dict[str, Any] = {"path": _safe_relpath(root, input_path)}
    try:
        stat = input_path.stat()
        info["sha256"] = _hash_file(input_path)
        info["bytes"] = stat.st_size
        info["mtime"] = int(stat.st_mtime)
    except Exception:
        info["sha256"] = None
    return info


def _build_inputs_fingerprint(
    ctx: PipelineContext,
    *,
    vocab: Dict[str, Any],
    list_whitelist: Dict[str, Any],
    list_blacklist: Dict[str, Any],
    whitelist_path: Path,
    blacklist_path: Path,
    vocab_path: Path | None,
) -> Dict[str, Any]:
    from app.utils import normalize as normalize_utils

    wl_norm = user_lists.normalize_list_data(list_whitelist)
    bl_norm = user_lists.normalize_list_data(list_blacklist)
    vocab_norm = vocab if isinstance(vocab, dict) else {}
    flags = dict(ctx.flags)
    flags.pop("prompt_version", None)
    vocab_present = bool(vocab_path and fs.exists(vocab_path))
    whitelist_present = fs.exists(whitelist_path)
    blacklist_present = fs.exists(blacklist_path)

    return {
        "pipeline": {
            "version": ctx.pipeline_version,
            "contract_version": output_contract.CONTRACT_VERSION,
        },
        "normalization": {
            "version": normalize_utils.NORMALIZATION_VERSION,
        },
        "novel": ctx.input_fingerprint or _input_fingerprint(ctx.novel_path, ctx.root),
        "limits": {
            "limit_chapters": ctx.limit_chapters,
            "limit_sentences": ctx.limit_sentences,
        },
        "flags": flags,
        "vocab": {
            "path": _safe_relpath(ctx.root, vocab_path) if vocab_path else None,
            "sha256": _hash_payload(vocab_norm) if vocab_norm else None,
            "present": vocab_present,
        },
        "lists": {
            "whitelist_path": _safe_relpath(ctx.book_root, whitelist_path),
            "blacklist_path": _safe_relpath(ctx.book_root, blacklist_path),
            "whitelist_hash": user_lists.list_hash(wl_norm),
            "blacklist_hash": user_lists.list_hash(bl_norm),
            "whitelist_present": whitelist_present,
            "blacklist_present": blacklist_present,
            "list_rules_hash": _hash_payload(user_lists.LIST_RULES),
        },
    }


def _build_inputs_fingerprint_components(
    ctx: PipelineContext, inputs_fingerprint: Dict[str, Any]
) -> Dict[str, Any]:
    pipeline = inputs_fingerprint.get("pipeline") if isinstance(inputs_fingerprint, dict) else {}
    normalization = inputs_fingerprint.get("normalization") if isinstance(inputs_fingerprint, dict) else {}
    vocab = inputs_fingerprint.get("vocab") if isinstance(inputs_fingerprint, dict) else {}
    lists = inputs_fingerprint.get("lists") if isinstance(inputs_fingerprint, dict) else {}
    novel = inputs_fingerprint.get("novel") if isinstance(inputs_fingerprint, dict) else {}
    return {
        "pipeline_version": pipeline.get("version") if isinstance(pipeline, dict) else None,
        "contract_version": pipeline.get("contract_version") if isinstance(pipeline, dict) else None,
        "normalization_version": normalization.get("version") if isinstance(normalization, dict) else None,
        "novel_hash": novel.get("sha256") if isinstance(novel, dict) else None,
        "vocab_hash": vocab.get("sha256") if isinstance(vocab, dict) else None,
        "vocab_present": vocab.get("present") if isinstance(vocab, dict) else None,
        "whitelist_hash": lists.get("whitelist_hash") if isinstance(lists, dict) else None,
        "blacklist_hash": lists.get("blacklist_hash") if isinstance(lists, dict) else None,
        "whitelist_present": lists.get("whitelist_present") if isinstance(lists, dict) else None,
        "blacklist_present": lists.get("blacklist_present") if isinstance(lists, dict) else None,
        "list_rules_hash": lists.get("list_rules_hash") if isinstance(lists, dict) else None,
    }


def _snapshot_input(ctx: PipelineContext) -> Optional[Path]:
    if not fs.exists(ctx.novel_path):
        return None
    dest = ctx.run_dir / RUN_INPUTS_DIRNAME / "source.txt"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ctx.novel_path, dest)
    except Exception:
        return None
    try:
        sha_path = dest.with_suffix(".sha256")
        sha_path.write_text(_hash_file(dest), encoding="utf-8")
    except Exception:
        pass
    return dest


def _build_run_params(
    *,
    limit_chapters: int | None,
    limit_sentences: int | None,
    stages: List[str] | None,
    from_stage: str | None,
    to_stage: str | None,
    resume: bool,
    no_cache: bool,
    force_stages: List[str] | None,
    invalidate_stages: List[str] | None,
    flags: Dict[str, Any],
) -> Dict[str, Any]:
    params: Dict[str, Any] = {
        "low_confidence_threshold": _low_confidence_threshold(flags),
        "limit_chapters": limit_chapters,
        "limit_sentences": limit_sentences,
        "stages": stages,
        "from_stage": from_stage,
        "to_stage": to_stage,
        "resume": resume,
        "no_cache": no_cache,
        "force_stages": force_stages,
        "invalidate_stages": invalidate_stages,
        "flags": flags,
        "enable_speaker_summary": True,
    }
    for key in ("model_name", "provider", "chapter_split_strategy"):
        if key in flags:
            params[key] = flags.get(key)
    return params


def _init_job_manifest(ctx: PipelineContext, params: Dict[str, Any]) -> Dict[str, Any]:
    run_dir = _job_run_dir(ctx)
    run_dir.mkdir(parents=True, exist_ok=True)
    input_info = _input_fingerprint(ctx.novel_path, ctx.root)
    if ctx.input_snapshot_path is not None:
        input_info["snapshot_path"] = _safe_relpath(ctx.run_dir, ctx.input_snapshot_path)
    if ctx.input_hash_mismatch is not None:
        input_info["hash_mismatch"] = ctx.input_hash_mismatch
    job = {
        "run_id": ctx.run_id,
        "book": ctx.book_name,
        "pipeline_version": ctx.pipeline_version,
        "git_commit": ctx.git_commit,
        "job_id": ctx.job_id,
        "status": "running",
        "started_at": ctx.started_at.isoformat(),
        "input": input_info,
        "params": params,
        "applied_limits": {
            "limit_chapters": ctx.limit_chapters,
            "limit_sentences": ctx.limit_sentences,
        },
        "inputs_fingerprint": ctx.inputs_fingerprint,
        "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
        "stages": [],
        "artifacts": [],
        "errors": [],
    }
    if ctx.replay_of:
        job["replay_of"] = ctx.replay_of
    if ctx.replay_policy:
        job["replay_policy"] = ctx.replay_policy
    if ctx.input_hash_mismatch is not None:
        job["input_mismatch"] = ctx.input_hash_mismatch
    if ctx.input_mismatch_reason:
        job["mismatch_reason"] = ctx.input_mismatch_reason
    _atomic_write_json(_job_manifest_path(ctx), job)
    return input_info


def _update_run_manifest(ctx: PipelineContext, updater: Callable[[Dict[str, Any]], None]) -> None:
    path = _run_manifest_path(ctx)
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    updater(data)
    _atomic_write_json(path, data)


def _build_capabilities(ctx: PipelineContext) -> Dict[str, Any]:
    try:
        from modules import config as mod_config
    except Exception:
        mod_config = None

    features = {
        "hybrid_inference": not ctx.flags.get("skip_hybrid", False),
        "zero_shot_action": not ctx.flags.get("skip_zero_shot_action", False),
        "zero_shot_task": not ctx.flags.get("skip_zero_shot_task", False),
        "zero_shot_emotion": not ctx.flags.get("skip_zero_shot_emotion", False),
        "zero_shot_emotion_strength": not ctx.flags.get("skip_zero_shot_emotion_strength", False),
        "emotion_strength": not ctx.flags.get("skip_emotion_strength", False),
        "speaker_perspective": not ctx.flags.get("skip_speaker", False),
        "graphs": not ctx.flags.get("skip_graphs", False),
        "mission_timeline": not ctx.flags.get("skip_mission_timeline", False),
        "character_relations": not ctx.flags.get("skip_character_rel", False),
    }

    models = {
        "nli_model": getattr(mod_config, "HF_NLI_MODEL", None) if mod_config else None,
        "ner_model": getattr(mod_config, "HF_MODEL_NAME", None) if mod_config else None,
        "provider": ctx.flags.get("provider"),
        "model_name": ctx.flags.get("model_name"),
    }

    return {
        "features": features,
        "models": models,
    }


def _init_run_manifest(
    ctx: PipelineContext,
    params: Dict[str, Any],
    input_info: Dict[str, Any],
    *,
    enabled_stages: List[str],
    skipped_stages: List[str],
) -> None:
    manifest = {
        "schema_version": "1.0",
        "run_id": ctx.run_id,
        "book": ctx.book_name,
        "pipeline_version": ctx.pipeline_version,
        "git_sha": ctx.git_commit,
        "job_id": ctx.job_id,
        "status": "running",
        "start_time": ctx.started_at.isoformat(),
        "end_time": None,
        "enabled_stages": enabled_stages,
        "skipped_stages": skipped_stages,
        "input": input_info,
        "params": params,
        "applied_limits": {
            "limit_chapters": ctx.limit_chapters,
            "limit_sentences": ctx.limit_sentences,
        },
        "inputs_fingerprint": ctx.inputs_fingerprint,
        "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
        "capabilities": _build_capabilities(ctx),
        "stages": [],
        "artifacts": [],
        "errors": [],
        "warnings": [],
        "run_warnings": [],
        "run_errors": [],
    }
    _atomic_write_json(_run_manifest_path(ctx), manifest)


def _record_warning(ctx: PipelineContext, code: str, message: str, *, stage: str | None = None, hint: str | None = None) -> None:
    entry = {
        "warning_code": code,
        "stage": stage,
        "message": message,
        "hint": hint,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }

    def _apply(data: Dict[str, Any]) -> None:
        warnings = data.get("warnings")
        if not isinstance(warnings, list):
            warnings = []
        warnings.append(entry)
        data["warnings"] = warnings

    _update_job_manifest(ctx, _apply)
    _update_run_manifest(ctx, _apply)


def _record_run_issue(
    ctx: PipelineContext,
    *,
    kind: str,
    message: str,
    stage: str | None = None,
    hint: str | None = None,
) -> None:
    entry = {
        "message": message,
        "stage": stage,
        "hint": hint,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }
    target_list = "run_errors" if kind == "error" else "run_warnings"

    if kind == "error":
        ctx.run_errors.append(entry)
    else:
        ctx.run_warnings.append(entry)

    def _apply(data: Dict[str, Any]) -> None:
        items = data.get(target_list)
        if not isinstance(items, list):
            items = []
        items.append(entry)
        data[target_list] = items

    _update_job_manifest(ctx, _apply)
    _update_run_manifest(ctx, _apply)

def _upsert_stage(stages: List[Dict[str, Any]], entry: Dict[str, Any]) -> None:
    stage_id = entry.get("id") or entry.get("name")
    for stage in stages:
        if stage.get("id") == stage_id or stage.get("name") == stage_id:
            stage.update(entry)
            return
    stages.append(entry)


def _upsert_artifact(artifacts: List[Dict[str, Any]], entry: Dict[str, Any]) -> None:
    key = entry.get("path") or entry.get("name")
    for artifact in artifacts:
        if artifact.get("path") == key or artifact.get("name") == entry.get("name"):
            artifact.update(entry)
            return
    artifacts.append(entry)


def _logical_name_for_filename(filename: str) -> str:
    for key, value in output_contract.ALL_ARTIFACTS.items():
        if value == filename:
            return key
    return Path(filename).stem


def _artifact_schema_version(filename: str) -> Optional[str]:
    try:
        from app.utils import schema as schema_defs
    except Exception:
        return None
    if filename in schema_defs.SCHEMAS:
        return "1.0"
    return None


def _update_job_manifest(ctx: PipelineContext, updater: Callable[[Dict[str, Any]], None]) -> None:
    path = _job_manifest_path(ctx)
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    updater(data)
    _atomic_write_json(path, data)


def _artifact_entry(path: Path, run_dir: Path, book_root: Path, threshold: float) -> Dict[str, Any]:
    exists = fs.is_file(path)
    filename = path.name
    logical_name = _logical_name_for_filename(filename)
    size = None
    digest = None
    if exists:
        try:
            size = path.stat().st_size
        except Exception:
            size = None
        try:
            digest = f"sha256:{_hash_file(path)}"
        except Exception:
            digest = None
    entry: Dict[str, Any] = {
        "name": logical_name,
        "filename": filename,
        "path": _safe_relpath(run_dir, path),
        "exists": exists,
        "size": size,
        "hash": digest,
        "schema_version": _artifact_schema_version(filename),
        "run_relpath": _relpath_or_none(path, run_dir),
        "book_relpath": _relpath_or_none(path, book_root),
        "n": None,
        "stats": None,
        "low_confidence_threshold": None,
        "low_confidence_n": None,
        "low_confidence_rate": None,
        "confidence": None,
        "warnings_count": None,
        "sampled": False if exists else None,
        "sample": None,
    }
    if exists and path.suffix.lower() == ".json":
        data = _read_json(path, None)
        if isinstance(data, list):
            entry["n"] = len(data)
        elif isinstance(data, dict):
            entry["n"] = len(data)
        elif data is None:
            entry["n"] = 0
        else:
            entry["n"] = 1
        if filename in ("semantic_relations.json", "timeline.json") and isinstance(data, list):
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
    return entry


def _record_stage(ctx: PipelineContext, entry: Dict[str, Any]) -> None:
    def _apply(data: Dict[str, Any]) -> None:
        stages = data.get("stages")
        if not isinstance(stages, list):
            stages = []
        _upsert_stage(stages, entry)
        data["stages"] = stages

    _update_job_manifest(ctx, _apply)
    _update_run_manifest(ctx, _apply)


def _record_artifacts(ctx: PipelineContext, paths: List[str | Path]) -> None:
    run_dir = _job_run_dir(ctx)
    threshold = _low_confidence_threshold(ctx.flags)
    entries = []
    for item in paths:
        path = Path(item)
        if not path.is_absolute() and not path.drive:
            path = _resolve_path(ctx, str(path))
        entries.append(_artifact_entry(path, run_dir, ctx.book_root, threshold))

    def _apply(data: Dict[str, Any]) -> None:
        artifacts = data.get("artifacts")
        if not isinstance(artifacts, list):
            artifacts = []
        for entry in entries:
            _upsert_artifact(artifacts, entry)
        data["artifacts"] = artifacts

    _update_job_manifest(ctx, _apply)


def _stage_status_map(ctx: PipelineContext) -> Dict[str, str]:
    job = _read_json(_job_manifest_path(ctx), {})
    stages = job.get("stages") if isinstance(job, dict) else None
    if not isinstance(stages, list):
        return {}
    status_map: Dict[str, str] = {}
    for stage in stages:
        if not isinstance(stage, dict):
            continue
        stage_id = stage.get("id") or stage.get("name")
        if stage_id:
            status_map[str(stage_id)] = str(stage.get("status") or "")
    return status_map


def _artifact_manifest_entry(
    ctx: PipelineContext,
    filename: str,
    *,
    required: bool,
    stage_status: Dict[str, str],
    skipped: set[str],
) -> Dict[str, Any]:
    path = _resolve_path(ctx, filename)
    exists = fs.is_file(path)
    size = None
    digest = None
    if exists:
        try:
            size = path.stat().st_size
        except Exception:
            size = None
        try:
            digest = f"sha256:{_hash_file(path)}"
        except Exception:
            digest = None
    run_relpath = _relpath_or_none(path, ctx.run_dir)
    book_relpath = _relpath_or_none(path, ctx.book_root)
    display_path = run_relpath or book_relpath or _safe_relpath(ctx.run_dir, path)

    stage_id = ARTIFACT_STAGE_MAP.get(filename)
    missing_reason = None
    if not exists:
        if stage_id in skipped or stage_status.get(stage_id) == "skipped":
            missing_reason = "skipped"
        elif stage_status.get(stage_id) == "failed":
            missing_reason = "failed"
        else:
            missing_reason = "missing"

    return {
        "name": _logical_name_for_filename(filename),
        "filename": filename,
        "path": display_path,
        "exists": exists,
        "size": size,
        "hash": digest,
        "schema_version": _artifact_schema_version(filename),
        "required": required,
        "stage_id": stage_id,
        "missing_reason": missing_reason,
        "run_relpath": run_relpath,
        "book_relpath": book_relpath,
    }


def _build_run_manifest_artifacts(ctx: PipelineContext, *, skipped: set[str]) -> List[Dict[str, Any]]:
    stage_status = _stage_status_map(ctx)
    entries: List[Dict[str, Any]] = []
    for filename in REQUIRED_OUTPUTS:
        entries.append(
            _artifact_manifest_entry(
                ctx,
                filename,
                required=True,
                stage_status=stage_status,
                skipped=skipped,
            )
        )
    for filename in OPTIONAL_OUTPUTS:
        entries.append(
            _artifact_manifest_entry(
                ctx,
                filename,
                required=False,
                stage_status=stage_status,
                skipped=skipped,
            )
        )
    return entries


def _collect_stage_manifest_files(ctx: PipelineContext) -> Dict[str, Dict[str, Any]]:
    files: Dict[str, Dict[str, Any]] = {}
    for path in sorted(ctx.book_dir.iterdir()):
        if path.name == ".work":
            continue
        if fs.is_file(path):
            files[path.name] = {
                "bytes": path.stat().st_size,
                "sha256": _hash_file(path),
                "mtime": int(path.stat().st_mtime),
            }
    metadata_path = ctx.run_dir / "metadata.json"
    if fs.exists(metadata_path):
        files["metadata.json"] = {
            "bytes": metadata_path.stat().st_size,
            "sha256": _hash_file(metadata_path),
            "mtime": int(metadata_path.stat().st_mtime),
        }
    return files


def _collect_stage_status(ctx: PipelineContext) -> List[Dict[str, Any]]:
    stage_status: List[Dict[str, Any]] = []
    for stage_dir in sorted(ctx.work_dir.iterdir()):
        if not fs.is_dir(stage_dir):
            continue
        done_path = stage_dir / ".done"
        if not fs.exists(done_path):
            continue
        try:
            status = json.loads(done_path.read_text(encoding="utf-8"))
        except Exception:
            status = {"id": stage_dir.name, "status": "unknown"}
        if "id" not in status and "stage_id" in status:
            status["id"] = status.get("stage_id")
        outputs = status.get("outputs")
        if isinstance(outputs, dict):
            status["outputs"] = list(outputs.keys())
            status["outputs_hashes"] = outputs
        cache_info = ctx.stage_cache.get(status.get("id", ""))
        if cache_info:
            status["cache"] = cache_info.get("cache", status.get("cache"))
            status["cache_hit"] = cache_info.get("cache_hit")
            status["cache_reason"] = cache_info.get("cache_reason")
        stage_status.append(status)
    return stage_status


def _write_stage_manifest(ctx: PipelineContext, *, finished_at: str | None = None) -> Path:
    manifest_path = ctx.paths.run_file("manifest.json") if ctx.paths else ctx.run_dir / "manifest.json"
    manifest = {
        "schema_version": "1.0",
        "book_name": ctx.book_name,
        "novel_path": str(ctx.novel_path),
        "pipeline_version": ctx.pipeline_version,
        "started_at": ctx.started_at.isoformat(),
        "finished_at": finished_at or datetime.now(timezone.utc).isoformat(),
        "stages": _collect_stage_status(ctx),
        "files": _collect_stage_manifest_files(ctx),
        "required_outputs": REQUIRED_OUTPUTS,
        "optional_outputs": OPTIONAL_OUTPUTS,
        "optional_features": {
            "graphs": fs.exists(ctx.paths.artifact("graph") if ctx.paths else ctx.book_dir / "graph.json")
            or fs.exists(ctx.paths.artifact("semantic_graph") if ctx.paths else ctx.book_dir / "semantic_graph.json"),
            "mission_timeline": fs.exists(
                ctx.paths.artifact("mission_timeline") if ctx.paths else ctx.book_dir / "mission_timeline.json"
            ),
            "speaker_summary": fs.exists(
                ctx.paths.artifact("speaker_summary") if ctx.paths else ctx.book_dir / "speaker_summary.json"
            ),
        },
        "warnings": [],
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest_path


def _record_error(ctx: PipelineContext, stage_id: str, exc: Exception) -> Dict[str, Any]:
    error_type = _classify_exception(exc, stage_id)
    error_code = _classify_error_code(exc)
    trace = "".join(traceback.format_exception(exc)).strip()
    if len(trace) > 4000:
        trace = trace[:4000] + "..."
    message = str(exc)
    hint = _error_hint(error_code, stage_id, message, exc)
    entry = {
        "type": error_type,
        "error_code": error_code,
        "stage": stage_id,
        "message": message,
        "hint": hint,
        "traceback": trace,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
    }

    def _apply(data: Dict[str, Any]) -> None:
        errors = data.get("errors")
        if not isinstance(errors, list):
            errors = []
        errors.append(entry)
        data["errors"] = errors

    _update_job_manifest(ctx, _apply)
    _update_run_manifest(ctx, _apply)
    return {
        "type": error_type,
        "error_code": error_code,
        "stage": stage_id,
        "message": message,
        "hint": hint,
    }


def _derive_run_status(ctx: PipelineContext, required_artifacts: List[str]) -> tuple[str, List[str]]:
    missing = [name for name in required_artifacts if not fs.exists(_resolve_path(ctx, name))]
    if missing and len(missing) == len(required_artifacts):
        return "failed", sorted(missing)
    if missing:
        return "partial", sorted(missing)
    return "completed", []


def _status_with_issues(status: str, ctx: PipelineContext) -> str:
    if ctx.run_errors and status == "completed":
        return "partial"
    return status


def _parse_lists_used(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, dict):
        if "whitelist" in value or "blacklist" in value:
            return bool(value.get("whitelist")) or bool(value.get("blacklist"))
        if "whitelist_loaded" in value or "blacklist_loaded" in value:
            return bool(value.get("whitelist_loaded")) or bool(value.get("blacklist_loaded"))
        if "whitelist_nonempty" in value or "blacklist_nonempty" in value:
            return bool(value.get("whitelist_nonempty")) or bool(value.get("blacklist_nonempty"))
        if "whitelist_used" in value or "blacklist_used" in value:
            return bool(value.get("whitelist_used")) or bool(value.get("blacklist_used"))
        return any(bool(v) for v in value.values() if isinstance(v, bool))
    return bool(value)


def _compute_lists_metadata(
    ctx: PipelineContext,
    prev_meta: Dict[str, Any],
    applied_artifacts: Iterable[str] | None = None,
) -> tuple[Dict[str, Any], bool]:
    wl_data = user_lists.normalize_list_data(ctx.list_whitelist)
    bl_data = user_lists.normalize_list_data(ctx.list_blacklist)
    wl_hash = user_lists.list_hash(wl_data)
    bl_hash = user_lists.list_hash(bl_data)
    whitelist_path, blacklist_path = user_lists.list_paths(ctx.book_root)
    whitelist_loaded = whitelist_path.exists()
    blacklist_loaded = blacklist_path.exists()
    whitelist_nonempty = user_lists.lists_used(wl_data)
    blacklist_nonempty = user_lists.lists_used(bl_data)
    lists_used = whitelist_loaded or blacklist_loaded
    current_used = lists_used

    prev = prev_meta if isinstance(prev_meta, dict) else {}
    prev_wl_hash = prev.get("whitelist_hash")
    prev_bl_hash = prev.get("blacklist_hash")
    prev_used = _parse_lists_used(prev.get("lists_used"))
    if not prev_used:
        prev_used = _parse_lists_used(prev.get("lists_used_detail"))
    try:
        prev_iter = int(prev.get("list_iteration") or 0)
    except Exception:
        prev_iter = 0

    hashes_changed = (prev_wl_hash != wl_hash) or (prev_bl_hash != bl_hash)
    if not current_used and not prev_used:
        hashes_changed = False
        list_iteration = 0
    elif hashes_changed:
        list_iteration = max(prev_iter, 0) + 1
    else:
        list_iteration = prev_iter

    applied = sorted(set(applied_artifacts or []))
    payload = {
        "lists_used": lists_used,
        "lists_used_detail": {
            "whitelist_loaded": whitelist_loaded,
            "blacklist_loaded": blacklist_loaded,
            "whitelist_nonempty": whitelist_nonempty,
            "blacklist_nonempty": blacklist_nonempty,
        },
        "lists_paths": {
            "whitelist": _safe_relpath(ctx.book_root, whitelist_path),
            "blacklist": _safe_relpath(ctx.book_root, blacklist_path),
        },
        "lists_applied_artifacts": applied,
        "lists_apply_mode": "post_extraction",
        "lists_rules": dict(user_lists.LIST_RULES),
        "lists_cache_invalidations": dict(ctx.lists_cache_invalidations),
        "whitelist_hash": wl_hash,
        "blacklist_hash": bl_hash,
        "list_iteration": list_iteration,
    }
    return payload, hashes_changed


METADATA_WRITER_VERSION = "stage_metadata_v2"


def _collect_extras(ctx: PipelineContext, contract_files: set[str]) -> List[Dict[str, Any]]:
    extras: List[Dict[str, Any]] = []
    for path in sorted(ctx.book_dir.iterdir()):
        if not fs.is_file(path):
            continue
        if path.name in contract_files:
            continue
        if path.name.startswith("."):
            continue
        try:
            entry = {
                "name": path.name,
                "path": _safe_relpath(ctx.book_root, path),
                "bytes": path.stat().st_size,
                "sha256": _hash_file(path),
                "mtime": int(path.stat().st_mtime),
            }
        except Exception:
            entry = {"name": path.name, "path": _safe_relpath(ctx.book_root, path)}
        extras.append(entry)
    return extras


def _write_metadata(
    path: Path,
    payload: Dict[str, Any],
    *,
    writer_version: str,
    computed_from_manifest: Dict[str, Any],
) -> Dict[str, Any]:
    prev_meta = _read_json(path, {})
    prev = prev_meta if isinstance(prev_meta, dict) else {}
    merged = dict(prev)
    merged.update(payload)
    prev_run_id = prev.get("run_id")
    new_run_id = payload.get("run_id")
    if prev_run_id and new_run_id and prev_run_id == new_run_id:
        prev_warnings = prev.get("run_warnings")
        new_warnings = payload.get("run_warnings")
        if prev_warnings and prev_warnings != new_warnings:
            merged["previous_run_warnings"] = prev_warnings
        prev_errors = prev.get("run_errors")
        new_errors = payload.get("run_errors")
        if prev_errors and prev_errors != new_errors:
            merged["previous_run_errors"] = prev_errors
    merged["writer_version"] = writer_version
    merged["computed_from_manifest"] = computed_from_manifest
    _atomic_write_json(path, merged, fsync=True)
    return merged


def _build_run_metadata_payload(
    ctx: PipelineContext,
    *,
    status: str,
    missing_required: List[str],
    run_manifest: Dict[str, Any],
    manifest_meta: Dict[str, Any],
) -> Dict[str, Any]:
    from app.utils import normalize as normalize_utils

    required_artifacts = list(output_contract.REQUIRED_ARTIFACTS.values())
    optional_artifacts = list(output_contract.OPTIONAL_ARTIFACTS.values())
    contract_files = set(required_artifacts + optional_artifacts)

    manifest_entries: Dict[str, Dict[str, Any]] = {}
    manifest_artifacts = run_manifest.get("artifacts") if isinstance(run_manifest, dict) else None
    if isinstance(manifest_artifacts, list):
        for item in manifest_artifacts:
            if not isinstance(item, dict):
                continue
            filename = item.get("filename") or item.get("name") or item.get("path")
            if filename:
                manifest_entries[str(filename)] = item

    present_contract: List[str] = []
    checksums: Dict[str, str] = {}
    for name in required_artifacts + optional_artifacts:
        entry = manifest_entries.get(name)
        if entry and "exists" in entry:
            exists = bool(entry.get("exists"))
        else:
            path = ctx.paths.artifact(name) if ctx.paths else ctx.book_dir / name
            exists = fs.is_file(path)
        if exists:
            present_contract.append(name)
            path = ctx.paths.artifact(name) if ctx.paths else ctx.book_dir / name
            if fs.is_file(path):
                checksums[name] = f"sha256:{_hash_file(path)}"

    optional_present = set(present_contract)
    optional_missing = [name for name in optional_artifacts if name not in optional_present]

    extras = _collect_extras(ctx, contract_files)
    threshold = _low_confidence_threshold(ctx.flags)
    artifacts: Dict[str, Any] = {}
    for key, filename in output_contract.REQUIRED_ARTIFACTS.items():
        path = ctx.paths.artifact(filename) if ctx.paths else _resolve_path(ctx, filename)
        entry: Dict[str, Any] = {
            "path": _safe_relpath(ctx.book_root, path),
            "exists": fs.is_file(path),
            "n": None,
            "stats": None,
            "confidence": None,
            "low_confidence_n": None,
            "low_confidence_threshold": None,
            "low_confidence_rate": None,
        }
        if entry["exists"] and path.suffix.lower() == ".json":
            data = _read_json(path, None)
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
        artifacts[key] = entry
    for key, filename in output_contract.OPTIONAL_ARTIFACTS.items():
        path = ctx.paths.artifact(filename) if ctx.paths else _resolve_path(ctx, filename)
        entry = {
            "path": _safe_relpath(ctx.book_root, path),
            "exists": fs.is_file(path),
            "n": None,
        }
        artifacts[key] = entry

    prev_meta = _read_json(_run_metadata_path(ctx), {})
    list_meta, _ = _compute_lists_metadata(
        ctx,
        prev_meta if isinstance(prev_meta, dict) else {},
        applied_artifacts=ctx.lists_applied_artifacts,
    )

    error_summary: List[Dict[str, Any]] = []
    manifest_errors = run_manifest.get("errors") if isinstance(run_manifest, dict) else None
    if isinstance(manifest_errors, list):
        for err in manifest_errors:
            if not isinstance(err, dict):
                continue
            error_summary.append(
                {
                    "type": err.get("type") or err.get("error_type"),
                    "error_code": err.get("error_code"),
                    "stage": err.get("stage"),
                    "message": err.get("message"),
                    "hint": err.get("hint"),
                }
            )

    data = {
        "book": ctx.book_name,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": status,
        "run_id": ctx.run_id,
        "contract_version": output_contract.CONTRACT_VERSION,
        "pipeline_version": ctx.pipeline_version or "unknown",
        "normalization_version": normalize_utils.NORMALIZATION_VERSION,
        "run_manifest_mtime": manifest_meta.get("mtime"),
        "run_manifest_hash": manifest_meta.get("sha256"),
        "low_confidence_threshold": threshold,
        "required_artifacts": required_artifacts,
        "missing_required": missing_required,
        "artifacts": artifacts,
        "outputs_present": sorted(present_contract),
        "outputs_missing": sorted(optional_missing),
        "artifacts_present": sorted(present_contract),
        "artifacts_missing": sorted(missing_required),
        "checksums": checksums,
        "applied_limits": {
            "limit_chapters": ctx.limit_chapters,
            "limit_sentences": ctx.limit_sentences,
        },
        "inputs_fingerprint": ctx.inputs_fingerprint,
        "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
        "run_warnings": list(ctx.run_warnings),
        "run_errors": list(ctx.run_errors),
        "error_summary": error_summary,
        "extras": extras,
    }
    data.update(list_meta)
    data["computed_from_manifest"] = manifest_meta
    return data


def _write_run_metadata(
    ctx: PipelineContext,
    *,
    status: str,
    missing_required: List[str],
    run_manifest: Dict[str, Any],
    manifest_meta: Dict[str, Any],
) -> Dict[str, Any]:
    payload = _build_run_metadata_payload(
        ctx,
        status=status,
        missing_required=missing_required,
        run_manifest=run_manifest,
        manifest_meta=manifest_meta,
    )
    return _write_metadata(
        _run_metadata_path(ctx),
        payload,
        writer_version=METADATA_WRITER_VERSION,
        computed_from_manifest=manifest_meta,
    )


def _update_metadata_summary(
    ctx: PipelineContext,
    *,
    status: str,
    ended_at: str,
    run_manifest: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    summary_path = ctx.book_root / "metadata_summary.json"
    prev_meta = _read_json(summary_path, {})
    data = prev_meta if isinstance(prev_meta, dict) else {}
    data.setdefault("book", ctx.book_name)
    data["generated_at"] = ended_at
    data["latest_run_id"] = ctx.run_id

    runs = data.get("runs")
    if not isinstance(runs, list):
        runs = []
    started_at = None
    if isinstance(run_manifest, dict):
        started_at = run_manifest.get("start_time") or run_manifest.get("started_at")
    entry = {
        "run_id": ctx.run_id,
        "status": status,
        "started_at": started_at or ctx.started_at.isoformat(),
        "ended_at": ended_at,
        "inputs_fingerprint": ctx.inputs_fingerprint,
    }
    updated = False
    for idx, existing in enumerate(runs):
        if isinstance(existing, dict) and existing.get("run_id") == ctx.run_id:
            runs[idx] = entry
            updated = True
            break
    if not updated:
        runs.append(entry)
    data["runs"] = runs
    _atomic_write_json(summary_path, data, fsync=True)
    return data


_DEPENDENCY_VERSIONS: Optional[Dict[str, str]] = None


def _get_dependency_versions() -> Dict[str, str]:
    global _DEPENDENCY_VERSIONS
    if _DEPENDENCY_VERSIONS is not None:
        return _DEPENDENCY_VERSIONS
    names = [
        "torch",
        "transformers",
        "jieba",
        "spacy",
        "LAC",
        "sentencepiece",
        "tokenizers",
    ]
    versions: Dict[str, str] = {}
    for name in names:
        try:
            versions[name] = importlib_metadata.version(name)
        except importlib_metadata.PackageNotFoundError:
            versions[name] = None
        except Exception:
            versions[name] = None
    _DEPENDENCY_VERSIONS = dict(sorted(versions.items()))
    return _DEPENDENCY_VERSIONS


def _stage_config(stage: Stage, ctx: PipelineContext) -> Dict[str, Any]:
    flags = dict(ctx.flags)
    flags.pop("prompt_version", None)
    return {
        "limit_chapters": ctx.limit_chapters,
        "limit_sentences": ctx.limit_sentences,
        "flags": flags,
        "inputs_fingerprint": ctx.inputs_fingerprint,
    }


def _stage_version_fingerprint(stage: Stage, ctx: PipelineContext) -> str:
    from modules import config as mod_config

    prompt_version = ctx.flags.get("prompt_version")
    if prompt_version is None:
        prompt_version = getattr(mod_config, "PROMPT_VERSION", "none")
    version_info: Dict[str, Any] = {
        "pipeline_version": ctx.pipeline_version,
        "python_version": platform.python_version(),
        "dependency_snapshot": _get_dependency_versions(),
    }
    if stage.id in {"40_inference", "50_semantic", "75_character_rel"}:
        version_info["nli_model"] = getattr(mod_config, "HF_NLI_MODEL", "")
        version_info["prompt_version"] = prompt_version
    if stage.id in {"60_timeline"}:
        version_info["ner_model"] = getattr(mod_config, "HF_MODEL_NAME", "")
    return json.dumps(version_info, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _resolve_path(ctx: PipelineContext, path_str: str) -> Path:
    candidate = Path(path_str)
    if candidate.is_absolute() or candidate.drive:
        return candidate
    if path_str.startswith(".work/") or path_str.startswith(".work\\"):
        rel = path_str.split("/", 1)[1] if "/" in path_str else path_str.split("\\", 1)[1]
        return ctx.work_dir / rel
    if path_str.startswith("novels/") or path_str.startswith("novels\\"):
        return ctx.root / path_str
    if path_str.startswith("_runs/") or path_str.startswith("_runs\\"):
        return ctx.book_root / path_str
    if path_str in ROOT_LEVEL_OUTPUTS:
        return ctx.book_root / path_str
    if path_str in RUN_LEVEL_OUTPUTS:
        return ctx.run_dir / path_str
    return ctx.book_dir / path_str


def _rel_path(ctx: PipelineContext, path: Path) -> str:
    try:
        rel = str(path.relative_to(ctx.work_dir)).replace("\\", "/")
        return f".work/{rel}"
    except Exception:
        pass
    try:
        rel = str(path.relative_to(ctx.root / "novels")).replace("\\", "/")
        return f"novels/{rel}"
    except Exception:
        pass
    try:
        return str(path.relative_to(ctx.book_dir)).replace("\\", "/")
    except Exception:
        pass
    try:
        return str(path.relative_to(ctx.book_root)).replace("\\", "/")
    except Exception:
        return str(path)


def _hash_paths(ctx: PipelineContext, paths: Iterable[Path]) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for path in paths:
        if fs.is_file(path):
            result[_rel_path(ctx, path)] = f"sha256:{_hash_file(path)}"
    return result


def _collect_input_details(
    stage: Stage, ctx: PipelineContext
) -> tuple[List[Dict[str, Any]], Dict[str, str], List[str], List[str]]:
    inputs_detail: List[Dict[str, Any]] = []
    inputs_map: Dict[str, str] = {}
    missing_required: List[str] = []
    missing_optional: List[str] = []

    def _add(path_str: str, required: bool) -> None:
        path = _resolve_path(ctx, path_str)
        rel = _rel_path(ctx, path)
        if fs.is_file(path):
            sha = _hash_file(path)
            inputs_detail.append(
                {
                    "path": rel,
                    "sha256": f"sha256:{sha}",
                    "bytes": path.stat().st_size,
                }
            )
            inputs_map[rel] = f"sha256:{sha}"
        else:
            inputs_detail.append({"path": rel, "missing": True})
            inputs_map[rel] = "missing"
            if required:
                missing_required.append(rel)
            else:
                missing_optional.append(rel)

    for path_str in stage.inputs:
        _add(path_str, True)
    for path_str in stage.optional_inputs:
        _add(path_str, False)

    inputs_detail.sort(key=lambda item: item.get("path", ""))
    return inputs_detail, inputs_map, missing_required, missing_optional


def _cache_signature(stage: Stage, ctx: PipelineContext, inputs_detail: List[Dict[str, Any]]) -> Dict[str, str]:
    config = _stage_config(stage, ctx)
    return {
        "inputs_hash": f"sha256:{_hash_canonical(inputs_detail)}",
        "config_hash": f"sha256:{_hash_canonical(config)}",
        "version_fingerprint": _stage_version_fingerprint(stage, ctx),
    }


def _load_done(stage: Stage, ctx: PipelineContext) -> Optional[Dict[str, Any]]:
    done_path = stage.done_path(ctx)
    if not fs.exists(done_path):
        return None
    try:
        return json.loads(done_path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _outputs_exist(ctx: PipelineContext, outputs: Dict[str, Any]) -> bool:
    if not isinstance(outputs, dict) or not outputs:
        return False
    for rel in outputs.keys():
        if not fs.exists(_resolve_path(ctx, rel)):
            return False
    return True


def _cache_match(
    stage: Stage,
    ctx: PipelineContext,
    cache_sig: Dict[str, str],
    done: Optional[Dict[str, Any]],
) -> tuple[bool, str]:
    if not done:
        return False, "no_done"
    if done.get("status") != "done":
        return False, "status_not_done"
    if not _outputs_exist(ctx, done.get("outputs", {})):
        return False, "missing_outputs"
    cache = done.get("cache")
    if not isinstance(cache, dict):
        return False, "missing_cache"
    if cache.get("inputs_hash") != cache_sig.get("inputs_hash"):
        return False, "inputs_changed"
    if cache.get("config_hash") != cache_sig.get("config_hash"):
        return False, "config_changed"
    if cache.get("version_fingerprint") != cache_sig.get("version_fingerprint"):
        return False, "version_changed"
    return True, "cache_hit"


REQUIRED_OUTPUTS = list(output_contract.REQUIRED_ARTIFACTS.values())

OPTIONAL_OUTPUTS = list(output_contract.OPTIONAL_ARTIFACTS.values())

ARTIFACT_STAGE_MAP = {
    "items.json": "10_items",
    "relations.json": "20_relations",
    "relations_with_context.json": "30_context",
    "inferred_relations.json": "40_inference",
    "semantic_relations.json": "50_semantic",
    "speaker_summary.json": "50_semantic",
    "timeline.json": "66_timeline_merge",
    "mission_timeline.json": "70_mission_timeline",
    "character_relations.json": "75_character_rel",
    "graph.json": "80_graphs",
    "semantic_graph.json": "80_graphs",
    "metadata.json": "90_metadata",
}

LIST_SENSITIVE_STAGES = (
    "10_items",
    "20_relations",
    "30_context",
    "40_inference",
    "50_semantic",
    "60_timeline",
    "70_mission_timeline",
    "75_character_rel",
    "80_graphs",
)

METADATA_OPTIONAL_INPUTS = [
    "timeline_base.json",
    "timeline_speaker.json",
    "mission_timeline.json",
    "character_relations.json",
    "graph.json",
    "semantic_graph.json",
    "inference_graph.json",
    "inference_graph_nodes.csv",
    "inference_graph_edges.csv",
    "semantic_graph_nodes.csv",
    "semantic_graph_edges.csv",
    "speaker_summary.json",
]


def _load_chapters(ctx: PipelineContext) -> Dict[str, List[str]]:
    from modules.parser import parse_novel

    ingest_path = ctx.paths.work("00_ingest", "chapters.json") if ctx.paths else ctx.work_dir / "00_ingest" / "chapters.json"
    if fs.exists(ingest_path):
        return json.loads(ingest_path.read_text(encoding="utf-8"))
    if not fs.exists(ctx.novel_path):
        raise FileNotFoundError(f"missing novel: {ctx.novel_path}")
    chapters = parse_novel(str(ctx.novel_path))
    limited: Dict[str, List[str]] = {}
    for i, (k, v) in enumerate(chapters.items()):
        if ctx.limit_chapters is not None and i >= ctx.limit_chapters:
            break
        limited[k] = v if ctx.limit_sentences is None else v[: ctx.limit_sentences]
    ingest_path.parent.mkdir(parents=True, exist_ok=True)
    ingest_path.write_text(json.dumps(limited, ensure_ascii=False, indent=2), encoding="utf-8")
    return limited


def _load_user_inputs(
    ctx: PipelineContext,
) -> tuple[
    Dict[str, Any],
    Dict[str, Any],
    Dict[str, Dict[str, List[str]]],
    Dict[str, Any],
    Dict[str, Any],
    Path | None,
]:
    from modules import custom_vocab, user_knowledge

    if ctx.paths:
        whitelist_path = ctx.paths.input("whitelist.json")
        blacklist_path = ctx.paths.input("blacklist.json")
        vocab_path = ctx.paths.input("vocab_overrides.json")
    else:
        input_dir = ctx.root / "input"
        whitelist_path = input_dir / "whitelist.json"
        blacklist_path = input_dir / "blacklist.json"
        vocab_path = input_dir / "vocab_overrides.json"

    def _load_with_warning(loader, path: Path, label: str, default):
        try:
            return loader(path)
        except FileNotFoundError:
            _record_warning(
                ctx,
                "MISSING_INPUT",
                f"{label} not found: {path}",
                stage="input",
                hint=f"Provide {path.name} or disable related stages.",
            )
            return default
        except Exception as exc:
            _record_run_issue(
                ctx,
                kind="warning",
                message=f"{label} invalid: {path} ({exc})",
                stage="input",
                hint="Fix the file or remove it to use defaults.",
            )
            return default

    whitelist_input = _load_with_warning(
        user_knowledge.load_whitelist,
        whitelist_path,
        "whitelist.json",
        user_knowledge.EMPTY.copy(),
    )
    blacklist_input = _load_with_warning(
        user_knowledge.load_blacklist,
        blacklist_path,
        "blacklist.json",
        user_knowledge.EMPTY.copy(),
    )
    vocab = _load_with_warning(
        custom_vocab.load_vocab,
        vocab_path,
        "vocab_overrides.json",
        custom_vocab.EMPTY.copy(),
    )
    whitelist_book, blacklist_book = user_lists.load_book_lists(ctx.book_root)
    merged_whitelist = user_lists.merge_lists(whitelist_input, whitelist_book)
    merged_blacklist = user_lists.merge_lists(blacklist_input, blacklist_book)
    whitelist = user_lists.add_legacy_time_key(merged_whitelist)
    blacklist = user_lists.add_legacy_time_key(merged_blacklist)
    return whitelist, blacklist, vocab, merged_whitelist, merged_blacklist, vocab_path


def build_stages(ctx: PipelineContext) -> List[Stage]:
    from modules import (
        character_relations,
        context_window,
        emotion_strength,
        graph_builder,
        hybrid_inference,
        inference,
        inference_graph,
        item,
        mission_timeline,
        relations,
        semantic_classifier,
        semantic_graph,
        semantic_summary,
        speaker_perspective,
        timeline,
    )
    from modules.config import VERBOSE

    whitelist, blacklist, vocab, list_whitelist, list_blacklist, vocab_path = _load_user_inputs(ctx)
    ctx.list_whitelist = list_whitelist
    ctx.list_blacklist = list_blacklist
    wl_path, bl_path = user_lists.list_paths(ctx.book_root)
    ctx.lists_used = (
        wl_path.exists()
        or bl_path.exists()
        or user_lists.lists_used(list_whitelist)
        or user_lists.lists_used(list_blacklist)
    )
    ctx.inputs_fingerprint = _build_inputs_fingerprint(
        ctx,
        vocab=vocab,
        list_whitelist=list_whitelist,
        list_blacklist=list_blacklist,
        whitelist_path=wl_path,
        blacklist_path=bl_path,
        vocab_path=vocab_path,
    )
    ctx.inputs_fingerprint_components = _build_inputs_fingerprint_components(ctx, ctx.inputs_fingerprint)
    _update_run_manifest(
        ctx,
        lambda data: data.update(
            {
                "inputs_fingerprint": ctx.inputs_fingerprint,
                "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
            }
        ),
    )
    _update_job_manifest(
        ctx,
        lambda data: data.update(
            {
                "inputs_fingerprint": ctx.inputs_fingerprint,
                "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
            }
        ),
    )

    def _load_json_list(path: Path, key: str = "name") -> List[str]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            _record_warning(
                ctx,
                "MISSING_INPUT",
                f"optional input missing: {path}",
                stage="input",
                hint="Provide the file or regenerate prior stages.",
            )
            return []
        except json.JSONDecodeError as exc:
            raise exc
        except Exception as exc:  # noqa: BLE001
            raise exc
        if not isinstance(data, list):
            raise SchemaValidationError(f"Expected list in {path}, got {type(data).__name__}")
        return [row.get(key, "") if isinstance(row, dict) else str(row) for row in data]

    def _load_json_value(path: Path, expect: type) -> Any:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Missing artifact: {path}") from exc
        except json.JSONDecodeError as exc:
            raise exc
        if not isinstance(data, expect):
            raise SchemaValidationError(f"Expected {expect.__name__} in {path}, got {type(data).__name__}")
        return data

    def stage_ingest(context: PipelineContext) -> List[str]:
        _load_chapters(context)
        work_path = context.paths.work("00_ingest", "chapters.json") if context.paths else context.work_dir / "00_ingest" / "chapters.json"
        return [str(work_path)]

    def stage_items(context: PipelineContext) -> List[str]:
        limited = _load_chapters(context)
        out_path = context.paths.artifact("items") if context.paths else context.book_dir / "items.json"
        out = item.extract_items(
            output_path=out_path,
            chapter_sentences=limited,
            limit_chapters=context.limit_chapters,
            limit_sentences=context.limit_sentences,
            whitelist=whitelist,
            blacklist=blacklist,
            vocab=vocab,
        )
        _apply_lists_for_stage("10_items", context, list_whitelist, list_blacklist)
        if VERBOSE:
            print(f"[stage items] {len(out)}")
        return [str(out_path)]

    def stage_relations(context: PipelineContext) -> List[str]:
        limited = _load_chapters(context)
        out_path = context.paths.artifact("relations") if context.paths else context.book_dir / "relations.json"
        items_path = context.paths.artifact("items") if context.paths else context.book_dir / "items.json"
        items = _load_json_list(items_path, key="name")
        relations_list = relations.extract_relations(
            limited,
            item_list=items,
            character_list=[],
            strict_mode=False,
            whitelist=whitelist,
            blacklist=blacklist,
            vocab=vocab,
        )
        out_path.write_text(json.dumps(relations_list, ensure_ascii=False, indent=2), encoding="utf-8")
        _apply_lists_for_stage("20_relations", context, list_whitelist, list_blacklist)
        return [str(out_path)]

    def stage_context(context: PipelineContext) -> List[str]:
        rel_path = context.paths.artifact("relations") if context.paths else context.book_dir / "relations.json"
        limited = _load_chapters(context)
        rels = _load_json_value(rel_path, list)
        enriched = context_window.enrich_with_context(rels, limited, window_size=1)
        ctx_path = context.paths.artifact("relations_with_context") if context.paths else context.book_dir / "relations_with_context.json"
        ctx_path.write_text(json.dumps(enriched, ensure_ascii=False, indent=2), encoding="utf-8")
        _apply_lists_for_stage("30_context", context, list_whitelist, list_blacklist)
        return [str(ctx_path)]

    def stage_inference(context: PipelineContext) -> List[str]:
        ctx_path = context.paths.artifact("relations_with_context") if context.paths else context.book_dir / "relations_with_context.json"
        inferred_path = context.paths.artifact("inferred_relations") if context.paths else context.book_dir / "inferred_relations.json"
        inference.extract_inferences(
            input_path=ctx_path,
            output_path=inferred_path,
            allow_zero_shot_action=not context.flags.get("skip_zero_shot_action", False),
            whitelist=whitelist,
            blacklist=blacklist,
            vocab=vocab,
        )
        _apply_lists_for_stage("40_inference", context, list_whitelist, list_blacklist)
        return [str(inferred_path)]

    def stage_semantic(context: PipelineContext) -> List[str]:
        inferred_path = context.paths.artifact("inferred_relations") if context.paths else context.book_dir / "inferred_relations.json"
        hybrid_path = context.paths.work("50_semantic", "hybrid_relations.json") if context.paths else context.work_dir / "50_semantic" / "hybrid_relations.json"
        hybrid_path.parent.mkdir(parents=True, exist_ok=True)
        semantic_path = context.paths.artifact("semantic_relations") if context.paths else context.book_dir / "semantic_relations.json"
        summary_path = context.paths.artifact("speaker_summary") if context.paths else context.book_dir / "speaker_summary.json"

        semantic_input = inferred_path
        if not context.flags.get("skip_hybrid", False):
            hybrid_inference.enrich_actions(
                input_path=inferred_path,
                output_path=hybrid_path,
            )
            semantic_input = hybrid_path
        semantic_classifier.extract_semantics(
            input_path=semantic_input,
            output_path=semantic_path,
            allow_zero_shot_task=not context.flags.get("skip_zero_shot_task", False),
            allow_zero_shot_emotion=not context.flags.get("skip_zero_shot_emotion", False),
            whitelist=whitelist,
            blacklist=blacklist,
            vocab=vocab,
        )
        if not context.flags.get("skip_emotion_strength", False):
            emotion_strength.annotate_emotion_strength(
                input_path=semantic_path,
                output_path=semantic_path,
                allow_zero_shot_emotion_strength=not context.flags.get("skip_zero_shot_emotion_strength", False),
                whitelist=whitelist,
                blacklist=blacklist,
                vocab=vocab,
            )
        if not context.flags.get("skip_speaker", False):
            speaker_perspective.annotate_speaker_perspective(
                input_path=semantic_path,
                output_path=semantic_path,
            )
        sem_tmp = _load_json_value(semantic_path, list)
        threshold = _low_confidence_threshold(context.flags)
        sem_tmp = semantic_summary.annotate_low_confidence(sem_tmp, threshold=threshold)
        semantic_path.write_text(json.dumps(sem_tmp, ensure_ascii=False, indent=2), encoding="utf-8")
        summary_written = False
        try:
            summary = semantic_summary.summarize_by_speaker(sem_tmp, min_conf=0.6, top_n=5)
            summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            summary_written = True
        except Exception as exc:  # noqa: BLE001
            _record_warning(
                context,
                "STAGE_WARNING",
                f"speaker_summary failed: {exc}",
                stage="50_semantic",
                hint="Speaker summary generation failed; semantic_relations is still available.",
            )
        outs = [str(semantic_path)]
        if summary_written:
            outs.append(str(summary_path))
        _apply_lists_for_stage("50_semantic", context, list_whitelist, list_blacklist)
        return outs

    def stage_speaker(context: PipelineContext) -> List[str]:
        timeline_path = context.paths.artifact("timeline_base.json") if context.paths else context.book_dir / "timeline_base.json"
        semantic_path = context.paths.artifact("semantic_relations") if context.paths else context.book_dir / "semantic_relations.json"
        if not fs.exists(timeline_path) or not fs.exists(semantic_path):
            return []
        timeline_rows = _load_json_value(timeline_path, list)
        sem_entries = _load_json_value(semantic_path, list)
        enriched = _enrich_timeline_with_semantics(timeline_rows, sem_entries)
        out_path = context.paths.artifact("timeline_speaker.json") if context.paths else context.book_dir / "timeline_speaker.json"
        out_path.write_text(json.dumps(enriched, ensure_ascii=False, indent=2), encoding="utf-8")
        return [str(out_path)]

    def _enrich_timeline_with_semantics(tl, sem_entries):
        if not tl or not sem_entries:
            return tl
        sent_index = {}
        for r in sem_entries:
            sent = r.get("sentence")
            if sent:
                sent_index.setdefault(sent, []).append(r)
        for row in tl:
            sent = row.get("sentence")
            if sent and sent in sent_index:
                src = sent_index[sent][0]
                row.setdefault("speaker", src.get("speaker", ""))
                row.setdefault("voice", src.get("voice", ""))
                row.setdefault("emotion_perspective", src.get("emotion_perspective", ""))
        return tl

    def stage_timeline(context: PipelineContext) -> List[str]:
        semantic_path = context.paths.artifact("semantic_relations") if context.paths else context.book_dir / "semantic_relations.json"
        sem_entries = _load_json_value(semantic_path, list)
        chapters = _load_chapters(context)
        timeline_data = timeline.extract_events_ner(chapters, whitelist=whitelist, blacklist=blacklist)
        timeline_data = _enrich_timeline_with_semantics(timeline_data, sem_entries)
        out_path = context.paths.artifact("timeline_base.json") if context.paths else context.book_dir / "timeline_base.json"
        out_path.write_text(json.dumps(timeline_data, ensure_ascii=False, indent=2), encoding="utf-8")
        _apply_lists_for_stage("60_timeline", context, list_whitelist, list_blacklist)
        return [str(out_path)]

    def _merge_timeline_row(base_row: Any, speaker_row: Any) -> Any:
        if not isinstance(base_row, dict):
            return base_row
        merged = dict(base_row)
        if isinstance(speaker_row, dict):
            for key, value in speaker_row.items():
                if key not in merged or merged[key] in ("", None):
                    merged[key] = value
        return merged

    def _merge_timeline_rows(base_rows: Any, speaker_rows: Any) -> List[Any]:
        if not isinstance(base_rows, list) or not base_rows:
            return speaker_rows if isinstance(speaker_rows, list) else []
        if not isinstance(speaker_rows, list) or not speaker_rows:
            return list(base_rows)
        if len(base_rows) == len(speaker_rows):
            return [
                _merge_timeline_row(base_rows[idx], speaker_rows[idx])
                for idx in range(len(base_rows))
            ]
        speaker_by_sentence: Dict[str, Any] = {}
        for row in speaker_rows:
            if isinstance(row, dict):
                sent = row.get("sentence")
                if sent and sent not in speaker_by_sentence:
                    speaker_by_sentence[sent] = row
        merged: List[Any] = []
        for row in base_rows:
            if isinstance(row, dict):
                merged.append(_merge_timeline_row(row, speaker_by_sentence.get(row.get("sentence"))))
            else:
                merged.append(row)
        return merged

    def stage_timeline_merge(context: PipelineContext) -> List[str]:
        base_path = context.paths.artifact("timeline_base.json") if context.paths else context.book_dir / "timeline_base.json"
        speaker_path = context.paths.artifact("timeline_speaker.json") if context.paths else context.book_dir / "timeline_speaker.json"
        if not fs.exists(base_path):
            raise FileNotFoundError(f"missing timeline_base.json: {base_path}")
        base_rows = _load_json_value(base_path, list)
        speaker_rows = _load_json_value(speaker_path, list) if fs.exists(speaker_path) else []
        data = _merge_timeline_rows(base_rows, speaker_rows)
        out_path = context.paths.artifact("timeline") if context.paths else context.book_dir / "timeline.json"
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return [str(out_path)]

    def stage_mission_timeline(context: PipelineContext) -> List[str]:
        sem_path = context.paths.artifact("semantic_relations") if context.paths else context.book_dir / "semantic_relations.json"
        out_path = context.paths.artifact("mission_timeline") if context.paths else context.book_dir / "mission_timeline.json"
        mission_timeline.extract_mission_timeline(sem_path, out_path)
        _apply_lists_for_stage("70_mission_timeline", context, list_whitelist, list_blacklist)
        return [str(out_path)]

    def stage_graphs(context: PipelineContext) -> List[str]:
        outputs: List[str] = []
        lists_used = context.lists_used
        rel_ctx_path = context.paths.artifact("relations_with_context") if context.paths else context.book_dir / "relations_with_context.json"
        inferred_path = context.paths.artifact("inferred_relations") if context.paths else context.book_dir / "inferred_relations.json"
        semantic_path = context.paths.artifact("semantic_relations") if context.paths else context.book_dir / "semantic_relations.json"
        if fs.exists(rel_ctx_path):
            out = context.paths.artifact("graph") if context.paths else context.book_dir / "graph.json"
            graph_builder.extract_graph(
                relations_with_context_path=rel_ctx_path,
                graph_output_path=out,
                whitelist=whitelist,
                blacklist=blacklist,
            )
            outputs.append(str(out))
            if lists_used:
                _mark_list_artifact(context, output_contract.ALL_ARTIFACTS["graph"])
        if fs.exists(inferred_path):
            out_json = context.paths.artifact("inference_graph.json") if context.paths else context.book_dir / "inference_graph.json"
            node_csv = context.paths.artifact("inference_graph_nodes.csv") if context.paths else context.book_dir / "inference_graph_nodes.csv"
            edge_csv = context.paths.artifact("inference_graph_edges.csv") if context.paths else context.book_dir / "inference_graph_edges.csv"
            inference_graph.extract_inference_graph(
                input_path=inferred_path,
                output_path=out_json,
                node_csv=node_csv,
                edge_csv=edge_csv,
            )
            outputs.extend([str(out_json), str(node_csv), str(edge_csv)])
            if lists_used:
                _mark_list_artifact(context, output_contract.ALL_ARTIFACTS["inference_graph"])
        if fs.exists(semantic_path):
            out_json = context.paths.artifact("semantic_graph") if context.paths else context.book_dir / "semantic_graph.json"
            node_csv = context.paths.artifact("semantic_graph_nodes.csv") if context.paths else context.book_dir / "semantic_graph_nodes.csv"
            edge_csv = context.paths.artifact("semantic_graph_edges.csv") if context.paths else context.book_dir / "semantic_graph_edges.csv"
            semantic_graph.extract_semantic_graph(
                input_path=semantic_path,
                output_path=out_json,
                node_csv=node_csv,
                edge_csv=edge_csv,
            )
            outputs.extend([str(out_json), str(node_csv), str(edge_csv)])
            if lists_used:
                _mark_list_artifact(context, output_contract.ALL_ARTIFACTS["semantic_graph"])
        return outputs

    def stage_character_rel(context: PipelineContext) -> List[str]:
        out_path = context.paths.artifact("character_relations") if context.paths else context.book_dir / "character_relations.json"
        character_relations.extract_character_relations(
            novel_path=context.novel_path,
            output_path=out_path,
            limit_chapters=context.limit_chapters,
            limit_sentences=context.limit_sentences,
            whitelist=whitelist,
            blacklist=blacklist,
        )
        if context.lists_used:
            _mark_list_artifact(context, output_contract.ALL_ARTIFACTS["character_relations"])
        return [str(out_path)]

    def stage_metadata(context: PipelineContext) -> List[str]:
        out_path = _run_metadata_path(context)
        if fs.exists(out_path):
            return [str(out_path)]
        return []

    def stage_manifest(context: PipelineContext) -> List[str]:
        manifest_path = _write_stage_manifest(context)
        return [str(manifest_path)]

    return [
        Stage(
            "00_ingest",
            "Ingest novel",
            [str(ctx.novel_path)],
            [".work/00_ingest/chapters.json"],
            func=stage_ingest,
        ),
        Stage(
            "10_items",
            "Extract items",
            [".work/00_ingest/chapters.json"],
            ["items.json"],
            func=stage_items,
        ),
        Stage(
            "20_relations",
            "Extract relations",
            ["items.json", ".work/00_ingest/chapters.json"],
            ["relations.json"],
            func=stage_relations,
        ),
        Stage(
            "30_context",
            "Context enrichment",
            ["relations.json", ".work/00_ingest/chapters.json"],
            ["relations_with_context.json"],
            func=stage_context,
        ),
        Stage(
            "40_inference",
            "Action inference",
            ["relations_with_context.json"],
            ["inferred_relations.json"],
            func=stage_inference,
        ),
        Stage(
            "50_semantic",
            "Semantic classification",
            ["inferred_relations.json"],
            ["semantic_relations.json"],
            optional_outputs=["speaker_summary.json"],
            func=stage_semantic,
        ),
        Stage(
            "60_timeline",
            "Timeline",
            [".work/00_ingest/chapters.json", "semantic_relations.json"],
            ["timeline_base.json"],
            func=stage_timeline,
        ),
        Stage(
            "65_speaker",
            "Speaker perspective (optional)",
            ["timeline_base.json", "semantic_relations.json"],
            ["timeline_speaker.json"],
            on_missing_input="warn",
            func=stage_speaker,
            optional=True,
        ),
        Stage(
            "66_timeline_merge",
            "Timeline merge",
            ["timeline_base.json"],
            ["timeline.json"],
            optional_inputs=["timeline_speaker.json"],
            func=stage_timeline_merge,
        ),
        Stage(
            "70_mission_timeline",
            "Mission timeline (optional)",
            ["semantic_relations.json"],
            ["mission_timeline.json"],
            on_missing_input="skip",
            func=stage_mission_timeline,
            optional=True,
        ),
        Stage(
            "75_character_rel",
            "Character relations (optional)",
            [str(ctx.novel_path)],
            ["character_relations.json"],
            on_missing_input="skip",
            func=stage_character_rel,
            optional=True,
        ),
        Stage(
            "80_graphs",
            "Graphs (optional)",
            ["relations_with_context.json", "inferred_relations.json", "semantic_relations.json"],
            ["graph.json", "semantic_graph.json"],
            on_missing_input="warn",
            optional_outputs=[
                "inference_graph.json",
                "inference_graph_nodes.csv",
                "inference_graph_edges.csv",
                "semantic_graph_nodes.csv",
                "semantic_graph_edges.csv",
            ],
            func=stage_graphs,
            optional=True,
        ),
        Stage(
            "90_metadata",
            "Metadata",
            [
                "items.json",
                "relations.json",
                "relations_with_context.json",
                "inferred_relations.json",
                "semantic_relations.json",
                "timeline.json",
            ],
            ["metadata.json"],
            optional_inputs=METADATA_OPTIONAL_INPUTS,
            func=stage_metadata,
        ),
        Stage("99_manifest", "Manifest", [], ["manifest.json"], func=stage_manifest),
    ]


def _execute_stage(
    stage: Stage,
    ctx: PipelineContext,
    *,
    inputs_detail: Optional[List[Dict[str, Any]]] = None,
    inputs_map: Optional[Dict[str, str]] = None,
    missing_required: Optional[List[str]] = None,
    missing_optional: Optional[List[str]] = None,
    cache_sig: Optional[Dict[str, str]] = None,
    cache_reason: Optional[str] = None,
) -> Dict[str, Any]:
    started_at = datetime.now(timezone.utc).isoformat()
    if inputs_detail is None or inputs_map is None or missing_required is None or missing_optional is None:
        inputs_detail, inputs_map, missing_required, missing_optional = _collect_input_details(stage, ctx)
    if cache_sig is None:
        cache_sig = _cache_signature(stage, ctx, inputs_detail)

    warnings: List[str] = []
    status = "done"
    if missing_required:
        if stage.on_missing_input == "skip":
            status = "skipped"
        elif stage.on_missing_input == "warn":
            warnings.append(f"missing inputs: {missing_required}")
        else:
            raise FileNotFoundError(f"{stage.id} missing inputs: {missing_required}")

    produced: List[str] = []
    if status == "done" and stage.func:
        produced = stage.func(ctx) or []

    output_paths: Dict[str, Path] = {}
    for path_str in produced:
        path = Path(path_str)
        output_paths[str(path)] = path
    for rel in stage.outputs + stage.optional_outputs:
        path = _resolve_path(ctx, rel)
        if fs.exists(path):
            output_paths[str(path)] = path

    outputs_hash = _hash_paths(ctx, output_paths.values())
    if cache_reason is None:
        cache_reason = "missing_inputs" if status == "skipped" else "executed"

    payload = {
        "id": stage.id,
        "stage_id": stage.id,
        "name": stage.name,
        "status": status,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "inputs": inputs_map,
        "inputs_detail": inputs_detail,
        "outputs": outputs_hash,
        "cache": cache_sig,
        "cache_hit": False,
        "cache_reason": cache_reason,
        "warnings": warnings,
        "notes": [],
    }
    stage.write_done(ctx, payload)
    return payload


def run_pipeline(
    *,
    book_name: str,
    novel_path: str | None,
    limit_chapters: int | None,
    limit_sentences: int | None,
    stages: List[str] | None = None,
    from_stage: str | None = None,
    to_stage: str | None = None,
    resume: bool = False,
    no_cache: bool = False,
    force_stages: List[str] | None = None,
    invalidate_stages: List[str] | None = None,
    progress_callback: Callable[[str, int], None] | None = None,
    event_callback: Callable[[Dict[str, Any]], None] | None = None,
    cancel_callback: Callable[[], bool] | None = None,
    flags: Dict[str, Any] | None = None,
    run_id_override: str | None = None,
    job_id: int | None = None,
    replay_of: str | None = None,
    replay_policy: str | None = None,
    input_hash_mismatch: bool | None = None,
    mismatch_reason: str | None = None,
) -> None:
    from modules.config import NOVEL_PATH

    ROOT = Path(__file__).resolve().parents[1]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    pipeline_version, git_commit = get_pipeline_version(ROOT)
    book = book_name or (Path(novel_path).stem if novel_path else Path(NOVEL_PATH).stem)
    base_out = ROOT / "output"
    base_out.mkdir(exist_ok=True)
    started_at = datetime.now(timezone.utc)
    raw_run_id = run_id_override or _build_default_run_id(started_at)
    run_id = sanitize_run_id(raw_run_id)
    if not run_id:
        run_id = sanitize_run_id(_build_default_run_id(started_at))
    book_root = base_out / book
    book_root.mkdir(exist_ok=True, parents=True)
    run_dir = book_root / RUNS_DIRNAME / run_id
    artifacts_dir = run_dir / RUN_ARTIFACTS_DIRNAME
    work_dir = run_dir / ".work"
    artifacts_dir.mkdir(exist_ok=True, parents=True)
    work_dir.mkdir(exist_ok=True, parents=True)

    ctx = PipelineContext(
        root=ROOT,
        book_name=book,
        novel_path=Path(novel_path) if novel_path else (ROOT / NOVEL_PATH),
        book_root=book_root,
        book_dir=artifacts_dir,
        run_dir=run_dir,
        work_dir=work_dir,
        pipeline_version=pipeline_version,
        git_commit=git_commit,
        run_id=run_id,
        limit_chapters=limit_chapters,
        limit_sentences=limit_sentences,
        flags=flags or {},
        replay_of=replay_of,
        replay_policy=replay_policy,
        input_hash_mismatch=input_hash_mismatch,
        input_mismatch_reason=mismatch_reason,
        job_id=job_id,
        progress_callback=progress_callback,
        started_at=started_at,
    )
    ctx.paths = PipelinePaths(ctx=ctx, input_dir=ctx.root / "input")
    lock_acquired = False
    resolver.acquire_book_lock(book_root, run_id)
    lock_acquired = True
    ctx.input_snapshot_path = _snapshot_input(ctx)

    error_summary: List[Dict[str, Any]] = []
    progress_stage_total = 0
    progress_stage_id = ""
    progress_stage_idx = 0
    progress_percent = 0
    try:
        params_payload = _build_run_params(
            limit_chapters=limit_chapters,
            limit_sentences=limit_sentences,
            stages=stages,
            from_stage=from_stage,
            to_stage=to_stage,
            resume=resume,
            no_cache=no_cache,
            force_stages=force_stages,
            invalidate_stages=invalidate_stages,
            flags=ctx.flags,
        )
        input_info = _init_job_manifest(ctx, params_payload)
        ctx.input_fingerprint = dict(input_info) if isinstance(input_info, dict) else {}
        _init_run_manifest(
            ctx,
            params_payload,
            input_info,
            enabled_stages=[],
            skipped_stages=[],
        )

        def _emit(event: Dict[str, Any]) -> None:
            if not event_callback:
                return
            try:
                event_callback(event)
            except Exception:
                pass

        all_stages = build_stages(ctx)
        summary = _read_json(ctx.book_root / "metadata_summary.json", {})
        prev_run_id = summary.get("latest_run_id") if isinstance(summary, dict) else None
        prev_meta = {}
        if prev_run_id:
            prev_meta = _read_json(ctx.book_root / RUNS_DIRNAME / str(prev_run_id) / "metadata.json", {})
        _, lists_changed = _compute_lists_metadata(
            ctx,
            prev_meta if isinstance(prev_meta, dict) else {},
            applied_artifacts=None,
        )
        ctx.lists_changed = lists_changed
        stage_map = {s.id: s for s in all_stages}
        explicit_selection = bool(stages or from_stage or to_stage)
        if stages:
            selected = [stage_map[sid] for sid in stages if sid in stage_map]
        elif from_stage or to_stage:
            ids = [s.id for s in all_stages]
            start_idx = ids.index(from_stage) if from_stage else 0
            end_idx = ids.index(to_stage) if to_stage else len(ids) - 1
            selected = all_stages[start_idx : end_idx + 1]
        else:
            selected = all_stages

        skip_ids = set()
        if ctx.flags.get("skip_graphs", False):
            skip_ids.add("80_graphs")
        if ctx.flags.get("skip_mission_timeline", False):
            skip_ids.add("70_mission_timeline")
        if ctx.flags.get("skip_character_rel", False):
            skip_ids.add("75_character_rel")
        if ctx.flags.get("skip_speaker", False):
            skip_ids.add("65_speaker")
        selected = [st for st in selected if st.id not in skip_ids]

        if not explicit_selection and not any(st.id == "90_metadata" for st in selected):
            selected.append(stage_map["90_metadata"])
        selected = [st for st in selected if st.id != "99_manifest"]
        selected.append(stage_map["99_manifest"])

        force_set = set(force_stages or [])
        invalidate_set = set(invalidate_stages or [])
        if ctx.lists_changed:
            for stage_id in LIST_SENSITIVE_STAGES:
                invalidate_set.add(stage_id)
                ctx.lists_cache_invalidations[stage_id] = "list_hash_changed"

        ctx.enabled_stages = [st.id for st in selected]
        ctx.skipped_stages = sorted(skip_ids)
        _update_run_manifest(
            ctx,
            lambda data: data.update(
                {
                    "enabled_stages": ctx.enabled_stages,
                    "skipped_stages": ctx.skipped_stages,
                }
            ),
        )
        progress_stage_total = len(selected)
        init_progress(
            ctx.run_dir,
            progress_stage_total,
            status="starting",
            stage="",
            stage_idx=0,
            percent=0,
            message="pipeline starting",
        )
    except Exception:
        if lock_acquired:
            try:
                resolver.release_book_lock(book_root, run_id)
            except Exception:
                pass
        raise

    run_error: Exception | None = None
    run_canceled = False
    try:
        for stage_idx, st in enumerate(selected, start=1):
            if cancel_callback and cancel_callback():
                raise PipelineCanceled(f"canceled before {st.id}")
            stage_started_at = datetime.now(timezone.utc).isoformat()
            _record_stage(
                ctx,
                {
                    "id": st.id,
                    "name": st.name,
                    "status": "running",
                    "started_at": stage_started_at,
                },
            )
            stage_total = progress_stage_total
            pct_denominator = stage_total if stage_total else 1
            stage_start_percent = int((stage_idx - 1) / pct_denominator * 100)
            progress_stage_id = st.id
            progress_stage_idx = stage_idx
            progress_percent = stage_start_percent
            update_progress(
                ctx.run_dir,
                status="running",
                stage=st.id,
                stage_idx=stage_idx,
                stage_total=stage_total,
                percent=stage_start_percent,
                message=st.name,
            )
            ctx.update_progress(f"{st.id} {st.name}", 0)
            if st.func is None:
                continue

            _emit(
                {
                    "event_type": "stage_start",
                    "stage_id": st.id,
                    "stage_name": st.name,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )

            if st.id in invalidate_set:
                done_path = st.done_path(ctx)
                if fs.exists(done_path):
                    done_path.unlink()

            inputs_detail, inputs_map, missing_required, missing_optional = _collect_input_details(st, ctx)
            cache_sig = _cache_signature(st, ctx, inputs_detail)
            done = _load_done(st, ctx)
            cache_hit, cache_reason = _cache_match(st, ctx, cache_sig, done)

            decision_reason = cache_reason
            should_run = True
            cache_enabled = resume and not no_cache

            if st.id == "99_manifest":
                decision_reason = "manifest_refresh"
                should_run = True
            elif st.id in invalidate_set:
                decision_reason = "invalidated"
                should_run = True
            elif st.id in force_set:
                decision_reason = "forced"
                should_run = True
            elif no_cache:
                decision_reason = "no_cache"
                should_run = True
            elif cache_enabled and cache_hit:
                decision_reason = "cache_hit"
                should_run = False
            else:
                decision_reason = "resume_disabled" if not resume else cache_reason
                should_run = True

            ctx.stage_cache[st.id] = {
                "cache": cache_sig,
                "cache_hit": not should_run and decision_reason == "cache_hit",
                "cache_reason": decision_reason,
            }

            if not should_run:
                if done:
                    updated = dict(done)
                    updated["cache"] = cache_sig
                    updated["cache_hit"] = True
                    updated["cache_reason"] = "cache_hit"
                    if updated != done:
                        st.write_done(ctx, updated)
                ctx.stages_run.append(st.id)
                _record_stage(
                    ctx,
                    {
                        "id": st.id,
                        "name": st.name,
                        "status": "cache_hit",
                        "started_at": stage_started_at,
                        "ended_at": datetime.now(timezone.utc).isoformat(),
                        "cache_hit": True,
                        "cache_reason": "cache_hit",
                    },
                )
                cache_outputs = []
                for name in st.outputs + st.optional_outputs:
                    path = _resolve_path(ctx, name)
                    if fs.exists(path):
                        cache_outputs.append(path)
                if cache_outputs:
                    _record_artifacts(ctx, cache_outputs)
                _emit(
                    {
                        "event_type": "stage_done",
                        "stage_id": st.id,
                        "stage_name": st.name,
                        "status": "cache_hit",
                        "cache_hit": True,
                        "cache_reason": "cache_hit",
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                end_percent = int(stage_idx / pct_denominator * 100)
                progress_percent = end_percent
                update_progress(
                    ctx.run_dir,
                    status="running",
                    stage=st.id,
                    stage_idx=stage_idx,
                    stage_total=stage_total,
                    percent=end_percent,
                    message=f"{st.name} (cache hit)",
                )
                _apply_lists_for_stage(st.id, ctx, ctx.list_whitelist, ctx.list_blacklist)
                ctx.update_progress(f"{st.id} cache_hit", 100)
                continue

            execute_reason = decision_reason
            if missing_required and st.on_missing_input == "skip":
                execute_reason = None
            try:
                payload = _execute_stage(
                    st,
                    ctx,
                    inputs_detail=inputs_detail,
                    inputs_map=inputs_map,
                    missing_required=missing_required,
                    missing_optional=missing_optional,
                    cache_sig=cache_sig,
                    cache_reason=execute_reason,
                )
            except Exception as exc:
                summary = _record_error(ctx, st.id, exc)
                error_summary.append(summary)
                _record_stage(
                    ctx,
                    {
                        "id": st.id,
                        "name": st.name,
                        "status": "failed",
                        "started_at": stage_started_at,
                        "ended_at": datetime.now(timezone.utc).isoformat(),
                    },
                )
                _emit(
                    {
                        "event_type": "stage_fail",
                        "stage_id": st.id,
                        "stage_name": st.name,
                        "error": str(exc),
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                    }
                )
                fail_msg = f"{st.name} failed: {type(exc).__name__}: {exc}"
                if len(fail_msg) > 300:
                    fail_msg = fail_msg[:300] + "..."
                progress_percent = stage_start_percent
                update_progress(
                    ctx.run_dir,
                    status="failed",
                    stage=st.id,
                    stage_idx=stage_idx,
                    stage_total=stage_total,
                    percent=stage_start_percent,
                    message=fail_msg,
                )
                raise
            ctx.stage_cache[st.id] = {
                "cache": cache_sig,
                "cache_hit": False,
                "cache_reason": payload.get("cache_reason", decision_reason),
            }
            ctx.stages_run.append(st.id)
            stage_status = payload.get("status", "done")
            if stage_status == "done":
                stage_status = "completed"
            _record_stage(
                ctx,
                {
                    "id": st.id,
                    "name": st.name,
                    "status": stage_status,
                    "started_at": stage_started_at,
                    "ended_at": datetime.now(timezone.utc).isoformat(),
                    "cache_hit": False,
                    "cache_reason": payload.get("cache_reason", decision_reason),
                },
            )
            outputs_list = list(payload.get("outputs", {}).keys())
            if outputs_list:
                _record_artifacts(ctx, outputs_list)
            _emit(
                {
                    "event_type": "stage_done",
                    "stage_id": st.id,
                    "stage_name": st.name,
                    "status": payload.get("status", "done"),
                    "cache_hit": False,
                    "cache_reason": payload.get("cache_reason", decision_reason),
                    "outputs": list(payload.get("outputs", {}).keys()),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            )
            end_percent = int(stage_idx / pct_denominator * 100)
            progress_percent = end_percent
            progress_status = payload.get("status", "done")
            update_progress(
                ctx.run_dir,
                status="running",
                stage=st.id,
                stage_idx=stage_idx,
                stage_total=stage_total,
                percent=end_percent,
                message=f"{st.name} ({progress_status})",
            )
            ctx.update_progress(f"{st.id} {payload.get('status', 'done')}", 100)
        if ctx.flags.get("validate_strict"):
            try:
                from app.utils.validate_outputs import validate_outputs_or_raise

                validate_outputs_or_raise(str(ctx.book_root))
            except Exception as exc:
                summary = _record_error(ctx, "schema_validation", exc)
                error_summary.append(summary)
                raise
    except PipelineCanceled as exc:
        run_error = exc
        run_canceled = True
        raise
    except Exception as exc:
        run_error = exc
        raise
    finally:
        ended_at = datetime.now(timezone.utc).isoformat()
        status, missing_required = _derive_run_status(ctx, REQUIRED_OUTPUTS)
        if run_error is not None:
            status = "failed"
        status = _status_with_issues(status, ctx)
        _record_artifacts(ctx, REQUIRED_OUTPUTS)
        _update_job_manifest(
            ctx,
            lambda data: data.update(
                {
                    "status": status,
                    "ended_at": ended_at,
                    "missing_required": missing_required,
                    "required_outputs": REQUIRED_OUTPUTS,
                }
            ),
        )
        if run_error is None and not run_canceled:
            refreshed_status, refreshed_missing = _derive_run_status(ctx, REQUIRED_OUTPUTS)
            if refreshed_status in {"completed", "partial"} and (
                refreshed_status != status or refreshed_missing != missing_required
            ):
                status = refreshed_status
                missing_required = refreshed_missing
                status = _status_with_issues(status, ctx)
                _update_job_manifest(
                    ctx,
                    lambda data: data.update(
                        {
                            "status": status,
                            "ended_at": ended_at,
                            "missing_required": missing_required,
                            "required_outputs": REQUIRED_OUTPUTS,
                        }
                    ),
                )
            if refreshed_status in {"completed", "partial"}:
                _write_stage_manifest(ctx, finished_at=ended_at)
        skipped_runtime = {sid for sid, st in _stage_status_map(ctx).items() if st == "skipped"}
        skipped_all = sorted(set(ctx.skipped_stages) | skipped_runtime)
        artifacts_manifest = _build_run_manifest_artifacts(ctx, skipped=set(skipped_all))
        if run_canceled:
            run_status = "canceled"
        elif status == "completed":
            run_status = "success"
        elif status == "partial":
            run_status = "partial"
        else:
            run_status = "failed"
        _update_run_manifest(
            ctx,
            lambda data: data.update(
                {
                    "status": run_status,
                    "end_time": ended_at,
                    "enabled_stages": ctx.enabled_stages,
                    "skipped_stages": skipped_all,
                    "required_artifacts": REQUIRED_OUTPUTS,
                    "optional_artifacts": OPTIONAL_OUTPUTS,
                    "missing_required": missing_required,
                    "artifacts": artifacts_manifest,
                    "inputs_fingerprint": ctx.inputs_fingerprint,
                    "inputs_fingerprint_components": ctx.inputs_fingerprint_components,
                    "run_warnings": list(ctx.run_warnings),
                    "run_errors": list(ctx.run_errors),
                    **({"default_selected_at": ended_at} if is_success_like(status) else {}),
                }
            ),
        )
        run_manifest_path = _run_manifest_path(ctx)
        run_manifest = _read_json(run_manifest_path, {}) if fs.exists(run_manifest_path) else {}
        manifest_meta: Dict[str, Any] = {"path": _safe_relpath(ctx.run_dir, run_manifest_path)}
        if fs.exists(run_manifest_path):
            try:
                manifest_meta["mtime"] = int(run_manifest_path.stat().st_mtime)
                manifest_meta["sha256"] = f"sha256:{_hash_file(run_manifest_path)}"
            except Exception:
                pass
        _write_run_metadata(
            ctx,
            status=status,
            missing_required=missing_required,
            run_manifest=run_manifest if isinstance(run_manifest, dict) else {},
            manifest_meta=manifest_meta,
        )
        _update_metadata_summary(
            ctx,
            status=status,
            ended_at=ended_at,
            run_manifest=run_manifest if isinstance(run_manifest, dict) else {},
        )
        if run_error is None and not run_canceled:
            if status == "completed":
                final_status = "done"
                final_message = "completed"
                final_percent = 100
            elif status == "partial":
                final_status = "partial"
                final_message = "missing required outputs"
                final_percent = 100
            else:
                final_status = "failed"
                final_message = "failed"
                final_percent = progress_percent
        else:
            final_status = "failed"
            if run_canceled:
                final_message = "canceled"
            elif run_error is not None:
                final_message = f"{type(run_error).__name__}: {run_error}"
            elif missing_required:
                final_message = "missing required outputs"
            else:
                final_message = "failed"
            if len(final_message) > 300:
                final_message = final_message[:300] + "..."
            final_percent = progress_percent
        finalize_progress(
            ctx.run_dir,
            status=final_status,
            stage=progress_stage_id,
            stage_idx=progress_stage_idx,
            stage_total=progress_stage_total,
            percent=final_percent,
            message=final_message,
        )
        try:
            resolver.set_latest_run_id(book_root, run_id)
        except Exception:
            pass
        if lock_acquired:
            try:
                resolver.release_book_lock(book_root, run_id)
            except Exception:
                pass


def list_stages() -> None:
    dummy_ctx = PipelineContext(
        root=Path("."),
        book_name="dummy",
        novel_path=Path("novels/dummy.txt"),
        book_root=Path("output/dummy"),
        book_dir=Path("output/dummy/_runs/dummy/artifacts"),
        run_dir=Path("output/dummy/_runs/dummy"),
        work_dir=Path("output/dummy/_runs/dummy/.work"),
        pipeline_version="local",
        git_commit=None,
        run_id="dummy",
        limit_chapters=None,
        limit_sentences=None,
    )
    for st in build_stages(dummy_ctx):
        print(
            f"{st.id}\t{st.name}\tinputs={','.join(st.inputs)} "
            f"outputs={','.join(st.outputs)} optional_inputs={','.join(st.optional_inputs)} "
            f"optional_outputs={','.join(st.optional_outputs)} optional={st.optional} "
            f"missing={st.on_missing_input}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage-based pipeline")
    parser.add_argument("--book-name", type=str, required=False, help="Output sub directory name")
    parser.add_argument("--novel-path", type=str, default=None, help="Override novel path")
    parser.add_argument("--limit-chapters", type=int, default=None, help="Limit number of chapters")
    parser.add_argument("--limit-sentences", type=int, default=None, help="Limit sentences per chapter")
    parser.add_argument("--preset", choices=["mvp", "full"], default="full", help="Apply pipeline preset")
    parser.add_argument("--list-stages", action="store_true")
    parser.add_argument("--stages", type=str, help="Comma separated stage ids to run")
    parser.add_argument("--from-stage", type=str, help="Start stage id")
    parser.add_argument("--to-stage", type=str, help="End stage id")
    parser.add_argument("--resume", action="store_true", help="Skip stages with .done")
    parser.add_argument("--no-cache", action="store_true", help="Ignore cache and rerun stages")
    parser.add_argument("--force-stage", type=str, help="Comma separated stage ids to force rerun")
    parser.add_argument("--invalidate", type=str, help="Comma separated stage ids to invalidate cache")
    parser.add_argument("--prompt-version", type=str, default=None, help="Prompt version tag for cache")
    parser.add_argument("--run-id", type=str, default=None, help="Reuse a specific run id")
    parser.add_argument(
        "--low-confidence-threshold",
        type=float,
        default=0.5,
        help="Threshold for low confidence tagging (0-1)",
    )
    for key, flag in SKIP_FLAG_MAP.items():
        parser.add_argument(flag, action="store_true", dest=key)
    parser.add_argument("--validate-strict", action="store_true", help="Fail run on schema validation errors")
    args = parser.parse_args()

    if args.list_stages:
        list_stages()
        raise SystemExit(0)

    if args.preset == "mvp":
        if args.limit_chapters is None:
            args.limit_chapters = PRESET_MVP_LIMIT_CHAPTERS
        if args.limit_sentences is None:
            args.limit_sentences = PRESET_MVP_LIMIT_SENTENCES
        for key in ("skip_graphs", "skip_speaker", "skip_mission_timeline", "skip_character_rel"):
            setattr(args, key, True)

    flags = {key: getattr(args, key) for key in SKIP_FLAG_MAP.keys()}
    flags.update(
        {
            "validate_strict": args.validate_strict,
            "prompt_version": args.prompt_version,
            "low_confidence_threshold": args.low_confidence_threshold,
        }
    )

    stage_list = args.stages.split(",") if args.stages else None
    force_list = args.force_stage.split(",") if args.force_stage else None
    invalidate_list = args.invalidate.split(",") if args.invalidate else None
    run_pipeline(
        book_name=args.book_name or "",
        novel_path=args.novel_path,
        limit_chapters=args.limit_chapters,
        limit_sentences=args.limit_sentences,
        stages=stage_list,
        from_stage=args.from_stage,
        to_stage=args.to_stage,
        resume=args.resume,
        no_cache=args.no_cache,
        force_stages=force_list,
        invalidate_stages=invalidate_list,
        flags=flags,
        run_id_override=args.run_id,
    )
