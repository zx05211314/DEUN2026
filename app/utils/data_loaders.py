from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path
from typing import Any, Dict, Tuple

from app.utils import fs, resolver
from app.utils.entity_registry import EntityRegistry, identity_registry
from app.utils.normalize import (
    DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    load_metadata,
    normalize_semantic_relations,
    normalize_timeline,
)


def load_json(path: Path, default):
    if not fs.exists(path):
        return default
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return digest.hexdigest()


def _canonicalize_record(data: Dict[str, Any], registry: EntityRegistry, *, string_fields=None, list_fields=None):
    string_fields = string_fields or []
    list_fields = list_fields or []
    for field in string_fields:
        if field in data:
            data[f"raw_{field}"] = data.get(field)
            data[field] = registry.canonicalize(data.get(field))
    for field in list_fields:
        if isinstance(data.get(field), list):
            data[field] = [registry.canonicalize(v) for v in data[field] if v is not None]


def _canonicalize_outputs(data: Dict[str, Any], registry: EntityRegistry) -> None:
    for rel in data.get("semantic_relations", []) or []:
        _canonicalize_record(
            rel,
            registry,
            string_fields=[
                "speaker",
                "target_speaker",
                "other_speaker",
                "subject",
                "object_character",
                "object_speaker",
                "target",
                "character",
                "voice",
            ],
            list_fields=["participants"],
        )

    for rel in data.get("relations", []) or []:
        _canonicalize_record(
            rel,
            registry,
            string_fields=["speaker", "target", "role", "character"],
            list_fields=["participants"],
        )

    for item in data.get("timeline", []) or []:
        _canonicalize_record(item, registry, string_fields=["speaker", "voice"], list_fields=["participants"])

    for item in data.get("mission_timeline", []) or []:
        _canonicalize_record(item, registry, string_fields=["speaker"], list_fields=["participants"])

    if isinstance(data.get("speaker_summary"), dict):
        summary = {}
        for name, entries in data["speaker_summary"].items():
            canonical = registry.canonicalize(name)
            summary.setdefault(canonical, []).extend(entries if isinstance(entries, list) else [])
        data["speaker_summary"] = summary

    for graph_key in ("graph", "semantic_graph"):
        graph = data.get(graph_key)
        if isinstance(graph, dict) and isinstance(graph.get("nodes"), list):
            for node in graph["nodes"]:
                _canonicalize_record(node, registry, string_fields=["name", "label"])


def load_outputs(
    book_dir: Path,
    registry: EntityRegistry | None = None,
    *,
    prefer_mode: str | None = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {}
    book_root = resolver.resolve_book_dir(book_dir)
    explicit_run_id = resolver.resolve_run_id(book_dir)
    if explicit_run_id:
        resolved = resolver.resolve_explicit_run(book_root, explicit_run_id)
    else:
        resolved = resolver.choose_run(book_root, prefer="default")
    if prefer_mode == "runs" and resolved.mode != "runs":
        raise FileNotFoundError(f"No run outputs found for {book_root}")
    if prefer_mode == "legacy":
        if not resolver.detect_legacy(book_root):
            raise FileNotFoundError(f"No legacy outputs found for {book_root}")
        resolved = resolver.ResolveResult(mode="legacy", selected=None, reason="legacy_mode", warnings=["legacy_forced"])
    data["resolve"] = resolved
    if resolved.mode == "missing":
        raise FileNotFoundError(f"No outputs found for {book_root}")
    data["metadata"] = load_metadata(book_root, run_id=resolved.run_id)

    def _manifest_meta(path: Path | None) -> Dict[str, Any]:
        if not path or not fs.exists(path):
            return {}
        meta: Dict[str, Any] = {}
        try:
            meta["mtime"] = int(path.stat().st_mtime)
            meta["sha256"] = f"sha256:{_hash_file(path)}"
        except Exception:
            pass
        return meta

    def _metadata_trusted(meta: Dict[str, Any], run_id: str | None, manifest_meta: Dict[str, Any]) -> bool:
        if not run_id or not isinstance(meta, dict):
            return False
        if meta.get("run_id") != run_id:
            return False
        if not meta.get("pipeline_version"):
            return False
        computed = meta.get("computed_from_manifest")
        if isinstance(computed, dict):
            if computed.get("sha256") and manifest_meta.get("sha256"):
                return computed.get("sha256") == manifest_meta.get("sha256")
            if computed.get("mtime") and manifest_meta.get("mtime"):
                return computed.get("mtime") == manifest_meta.get("mtime")
        if meta.get("run_manifest_hash") or meta.get("run_manifest_mtime"):
            if meta.get("run_manifest_hash") and manifest_meta.get("sha256"):
                return meta.get("run_manifest_hash") == manifest_meta.get("sha256")
            if meta.get("run_manifest_mtime") and manifest_meta.get("mtime"):
                return meta.get("run_manifest_mtime") == manifest_meta.get("mtime")
        return False

    manifest_meta = {}
    if resolved.mode == "runs" and resolved.selected:
        manifest_meta = _manifest_meta(resolver.run_manifest_path(book_root, resolved.selected.run_id))
    metadata_trusted = _metadata_trusted(data["metadata"], resolved.run_id, manifest_meta)
    threshold = (
        data["metadata"].get("low_confidence_threshold", DEFAULT_LOW_CONFIDENCE_THRESHOLD)
        if metadata_trusted
        else DEFAULT_LOW_CONFIDENCE_THRESHOLD
    )

    def _load_artifact(name: str, default):
        path = None
        if resolved.mode == "runs" and resolved.selected:
            path = resolver.resolve_artifact(book_root, name, run_id=resolved.selected.run_id)
        elif resolved.mode == "legacy":
            path = resolver.resolve_legacy_artifact(book_root, name)
        return load_json(path, default) if path else default

    def _load_timeline():
        for filename in ("timeline.json", "timeline_speaker.json", "timeline_base.json"):
            data = _load_artifact(filename, None)
            if data not in (None, []):
                return data
        return []

    data["items"] = _load_artifact("items.json", [])
    data["relations"] = _load_artifact("relations.json", [])
    data["semantic_relations"] = normalize_semantic_relations(
        _load_artifact("semantic_relations.json", []),
        threshold=threshold,
    )
    data["speaker_summary"] = _load_artifact("speaker_summary.json", {})
    data["character_relations"] = _load_artifact("character_relations.json", [])
    data["graph"] = _load_artifact("graph.json", {"nodes": [], "edges": []})
    data["semantic_graph"] = _load_artifact("semantic_graph.json", {"nodes": [], "edges": []})
    data["timeline"] = normalize_timeline(
        _load_timeline(),
        threshold=threshold,
    )
    data["mission_timeline"] = _load_artifact("mission_timeline.json", [])

    registry = registry or EntityRegistry.load()
    if not isinstance(registry, EntityRegistry):
        registry = identity_registry()
    _canonicalize_outputs(data, registry)
    data["entity_registry"] = registry
    return data


def sanitize_book_name(book_name: str) -> str:
    """Return a filesystem-safer book name by stripping risky characters."""
    cleaned = re.sub(r"[\\/:*?\"<>|]+", "", book_name or "").strip()
    return cleaned


def validate_novel_input(book_name: str, novel_path: Path | None) -> Tuple[bool, str, str, Path | None]:
    """Validate book name safety and novel file availability.

    Returns (is_valid, message, sanitized_book_name, resolved_path).
    """

    sanitized = sanitize_book_name(book_name)
    if not sanitized:
        return False, "書名不可為空且需為有效的資料夾名稱。", "", None

    resolved_path = novel_path or (Path("novels") / f"{sanitized}.txt")
    if not fs.exists(resolved_path):
        return False, f"找不到輸入檔：{resolved_path}", sanitized, resolved_path
    if resolved_path.stat().st_size <= 0:
        return False, "小說檔案為空，請提供含內容的檔案。", sanitized, resolved_path

    return True, "", sanitized, resolved_path
