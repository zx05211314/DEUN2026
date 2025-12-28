from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

LIST_KEYS = [
    "characters",
    "items",
    "places",
    "orgs",
    "timeline",
    "include_events",
    "exclude_events",
    "notes",
]

LIST_RULES = {
    "alias_first": True,
    "blacklist_overrides_whitelist": True,
}

DEFAULT_SCHEMA: Dict[str, Any] = {
    "characters": [],
    "items": [],
    "places": [],
    "orgs": [],
    "timeline": [],
    "include_events": [],
    "exclude_events": [],
    "aliases": {},
    "notes": [],
}


def _dedupe(values: Iterable[str]) -> List[str]:
    seen: set[str] = set()
    cleaned: List[str] = []
    for raw in values:
        text = str(raw).strip()
        if not text or text in seen:
            continue
        cleaned.append(text)
        seen.add(text)
    return cleaned


def _normalize_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return _dedupe([value])
    if isinstance(value, list):
        return _dedupe([str(v).strip() for v in value if str(v).strip()])
    return []


def _normalize_aliases(value: Any) -> Dict[str, str]:
    pairs: List[Tuple[str, str]] = []
    if isinstance(value, dict):
        pairs.extend(list(value.items()))
    elif isinstance(value, list):
        for entry in value:
            if isinstance(entry, dict):
                pairs.extend(list(entry.items()))
            elif isinstance(entry, str) and "=" in entry:
                left, right = entry.split("=", 1)
                pairs.append((left, right))
    result: Dict[str, str] = {}
    for raw_key, raw_val in pairs:
        key = str(raw_key).strip()
        val = str(raw_val).strip()
        if not key or not val:
            continue
        result[key] = val
    return result


def normalize_list_data(data: Any) -> Dict[str, Any]:
    normalized = {k: [] for k in LIST_KEYS}
    normalized["aliases"] = {}

    if isinstance(data, dict):
        for key in LIST_KEYS:
            normalized[key] = _normalize_list(data.get(key))

        timeline_values = _normalize_list(data.get("timeline"))
        time_values = _normalize_list(data.get("time"))
        if timeline_values or time_values:
            normalized["timeline"] = _dedupe(timeline_values + time_values)

        normalized["aliases"] = _normalize_aliases(data.get("aliases"))
    return normalized


def add_legacy_time_key(data: Dict[str, Any]) -> Dict[str, Any]:
    merged = normalize_list_data(data)
    merged["time"] = list(merged.get("timeline") or [])
    return merged


def merge_lists(base: Dict[str, Any], overlay: Dict[str, Any]) -> Dict[str, Any]:
    base_norm = normalize_list_data(base)
    overlay_norm = normalize_list_data(overlay)
    merged = {k: [] for k in LIST_KEYS}
    for key in LIST_KEYS:
        merged[key] = _dedupe(base_norm.get(key, []) + overlay_norm.get(key, []))
    aliases = dict(base_norm.get("aliases") or {})
    aliases.update(overlay_norm.get("aliases") or {})
    merged["aliases"] = aliases
    return merged


def lists_used(data: Dict[str, Any]) -> bool:
    for key in LIST_KEYS:
        if key == "notes":
            continue
        if data.get(key):
            return True
    return bool(data.get("aliases"))


def list_counts(data: Dict[str, Any]) -> Dict[str, int]:
    counts = {key: len(data.get(key) or []) for key in LIST_KEYS}
    counts["aliases"] = len(data.get("aliases") or {})
    return counts


def list_hash(data: Dict[str, Any]) -> str:
    payload = normalize_list_data(data)
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp_path.replace(path)


def load_list(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return normalize_list_data(DEFAULT_SCHEMA)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return normalize_list_data(DEFAULT_SCHEMA)
    return normalize_list_data(payload)


def save_list(path: Path, data: Dict[str, Any]) -> None:
    payload = normalize_list_data(data)
    _atomic_write_json(path, payload)


def list_dir(book_dir: Path) -> Path:
    return book_dir / "lists"


def list_paths(book_dir: Path) -> tuple[Path, Path]:
    base = list_dir(book_dir)
    return base / "whitelist.json", base / "blacklist.json"


def load_book_lists(book_dir: Path) -> tuple[Dict[str, Any], Dict[str, Any]]:
    whitelist_path, blacklist_path = list_paths(book_dir)
    return load_list(whitelist_path), load_list(blacklist_path)


def save_book_lists(book_dir: Path, whitelist: Dict[str, Any], blacklist: Dict[str, Any]) -> None:
    whitelist_path, blacklist_path = list_paths(book_dir)
    save_list(whitelist_path, whitelist)
    save_list(blacklist_path, blacklist)


def build_alias_map(whitelist: Dict[str, Any], blacklist: Dict[str, Any]) -> Dict[str, str]:
    alias_map: Dict[str, str] = {}
    alias_map.update(whitelist.get("aliases") or {})
    alias_map.update(blacklist.get("aliases") or {})
    return alias_map


def _canonical_set(values: Iterable[str], alias_map: Dict[str, str]) -> set[str]:
    return {alias_map.get(v, v) for v in values if v}


def _canonical(value: Any, alias_map: Dict[str, str]) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    return alias_map.get(stripped, stripped)


def _apply_aliases(record: Dict[str, Any], alias_map: Dict[str, str], fields: Iterable[str]) -> None:
    for key in fields:
        if key in record and isinstance(record[key], str):
            record[key] = _canonical(record[key], alias_map)


def apply_lists_to_items(
    items: List[Dict[str, Any]],
    whitelist: Dict[str, Any],
    blacklist: Dict[str, Any],
) -> List[Dict[str, Any]]:
    wl = normalize_list_data(whitelist)
    bl = normalize_list_data(blacklist)
    alias_map = build_alias_map(wl, bl)
    wl_items = _canonical_set(wl.get("items", []), alias_map)
    bl_items = _canonical_set(bl.get("items", []), alias_map)

    filtered: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for row in items:
        name = row.get("name") if isinstance(row, dict) else str(row)
        name = _canonical(name, alias_map)
        if not name:
            continue
        if name in bl_items:
            continue
        entry = dict(row) if isinstance(row, dict) else {"name": name}
        entry["name"] = name
        filtered.append(entry)
        seen.add(name)

    for name in sorted(wl_items):
        if name in seen or name in bl_items:
            continue
        filtered.append(
            {
                "name": name,
                "count": 0,
                "sample_sentences": [],
                "type": "custom",
                "attribute": "",
                "owner": [],
                "score": 0,
            }
        )
    return filtered


def apply_lists_to_relations(
    records: List[Dict[str, Any]],
    whitelist: Dict[str, Any],
    blacklist: Dict[str, Any],
) -> List[Dict[str, Any]]:
    wl = normalize_list_data(whitelist)
    bl = normalize_list_data(blacklist)
    alias_map = build_alias_map(wl, bl)
    wl_chars = _canonical_set(wl.get("characters", []), alias_map)
    bl_chars = _canonical_set(bl.get("characters", []), alias_map)
    wl_items = _canonical_set(wl.get("items", []), alias_map)
    bl_items = _canonical_set(bl.get("items", []), alias_map)
    wl_places = _canonical_set(wl.get("places", []), alias_map)
    bl_places = _canonical_set(bl.get("places", []), alias_map)
    wl_orgs = _canonical_set(wl.get("orgs", []), alias_map)
    bl_orgs = _canonical_set(bl.get("orgs", []), alias_map)
    wl_times = set(wl.get("timeline", []))
    bl_times = set(bl.get("timeline", []))

    filtered: List[Dict[str, Any]] = []
    alias_fields = {"character", "item", "location", "place", "org", "organization", "speaker", "subject", "object"}
    for row in records:
        if not isinstance(row, dict):
            continue
        entry = dict(row)
        _apply_aliases(entry, alias_map, alias_fields)

        char = entry.get("character") or entry.get("speaker") or entry.get("subject") or ""
        item = entry.get("item") or entry.get("object") or ""
        place = entry.get("location") or entry.get("place") or ""
        org = entry.get("org") or entry.get("organization") or ""
        time_val = entry.get("time") or ""

        if char in bl_chars:
            continue
        if item in bl_items:
            continue
        if place in bl_places:
            continue
        if org in bl_orgs:
            continue
        if time_val in bl_times:
            continue

        filtered.append(entry)
    return filtered


def apply_lists_to_timeline(
    records: List[Dict[str, Any]],
    whitelist: Dict[str, Any],
    blacklist: Dict[str, Any],
) -> List[Dict[str, Any]]:
    wl = normalize_list_data(whitelist)
    bl = normalize_list_data(blacklist)
    alias_map = build_alias_map(wl, bl)
    wl_chars = _canonical_set(wl.get("characters", []), alias_map)
    bl_chars = _canonical_set(bl.get("characters", []), alias_map)
    wl_places = _canonical_set(wl.get("places", []), alias_map)
    bl_places = _canonical_set(bl.get("places", []), alias_map)
    wl_times = set(wl.get("timeline", []))
    bl_times = set(bl.get("timeline", []))
    include_events = set(wl.get("include_events", []))
    exclude_events = set(bl.get("exclude_events", []))

    filtered: List[Dict[str, Any]] = []
    alias_fields = {"character", "location", "place", "speaker"}
    for row in records:
        if not isinstance(row, dict):
            continue
        entry = dict(row)
        _apply_aliases(entry, alias_map, alias_fields)

        event_text = str(entry.get("event") or entry.get("mission") or "").strip()
        if event_text and event_text in exclude_events:
            continue
        if event_text in include_events:
            filtered.append(entry)
            continue

        char = entry.get("character") or entry.get("speaker") or ""
        place = entry.get("location") or entry.get("place") or ""
        time_val = entry.get("time") or ""

        if char in bl_chars:
            continue
        if place in bl_places:
            continue
        if time_val in bl_times:
            continue

        filtered.append(entry)
    return filtered
