"""User-provided whitelist/blacklist loader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

from app.utils.errors import SchemaValidationError

DEFAULT: Dict[str, Any] = {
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
EMPTY = {**DEFAULT, "time": []}

def _normalize_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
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


def _load(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SchemaValidationError(f"knowledge file must be a dict: {path}")

    timeline_values = _normalize_list(data.get("timeline"))
    time_values = _normalize_list(data.get("time"))
    if timeline_values or time_values:
        timeline = list(dict.fromkeys(timeline_values + time_values))
    else:
        timeline = []

    return {
        "characters": _normalize_list(data.get("characters")),
        "items": _normalize_list(data.get("items")),
        "places": _normalize_list(data.get("places")),
        "orgs": _normalize_list(data.get("orgs")),
        "timeline": timeline,
        "include_events": _normalize_list(data.get("include_events")),
        "exclude_events": _normalize_list(data.get("exclude_events")),
        "aliases": _normalize_aliases(data.get("aliases")),
        "notes": _normalize_list(data.get("notes")),
        "time": timeline,
    }


def load_whitelist(path: Path | None) -> Dict[str, Any]:
    if path is None:
        return EMPTY.copy()
    return _load(path)


def load_blacklist(path: Path | None) -> Dict[str, Any]:
    if path is None:
        return EMPTY.copy()
    return _load(path)


def save_knowledge(
    whitelist: Dict[str, Any] | None = None,
    blacklist: Dict[str, Any] | None = None,
    *,
    whitelist_path: Path | None = None,
    blacklist_path: Path | None = None,
) -> None:
    if whitelist is not None:
        if whitelist_path is None:
            raise ValueError("whitelist_path is required when saving whitelist")
        whitelist_path.parent.mkdir(parents=True, exist_ok=True)
        whitelist_path.write_text(json.dumps(whitelist, ensure_ascii=False, indent=2), encoding="utf-8")
    if blacklist is not None:
        if blacklist_path is None:
            raise ValueError("blacklist_path is required when saving blacklist")
        blacklist_path.parent.mkdir(parents=True, exist_ok=True)
        blacklist_path.write_text(json.dumps(blacklist, ensure_ascii=False, indent=2), encoding="utf-8")


def as_sets(data: Dict[str, Any]) -> Dict[str, Set[str]]:
    result: Dict[str, Set[str]] = {}
    for key, value in data.items():
        if isinstance(value, list):
            result[key] = set(value)
        else:
            result[key] = set()
    return result
