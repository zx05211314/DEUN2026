"""Load user-provided vocab overrides for actions/emotions/missions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List

from app.utils.errors import SchemaValidationError

EMPTY = {"action": {}, "emotion": {}, "mission": {}}


def load_vocab(path: Path | None) -> Dict[str, Dict[str, List[str]]]:
    if path is None:
        return EMPTY.copy()
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SchemaValidationError(f"vocab_overrides.json must be a dict: {path}")
    out = {"action": {}, "emotion": {}, "mission": {}}
    for key in out.keys():
        section = data.get(key, {}) or {}
        if not isinstance(section, dict):
            raise SchemaValidationError(f"vocab_overrides.json[{key}] must be a dict: {path}")
        cleaned: Dict[str, List[str]] = {}
        for item_key, item_value in section.items():
            if not isinstance(item_value, list):
                raise SchemaValidationError(f"vocab_overrides.json[{key}][{item_key}] must be a list: {path}")
            cleaned[item_key] = item_value
        out[key] = cleaned
    return out


def save_vocab(vocab: Dict[str, Dict[str, List[str]]], path: Path | None) -> None:
    if path is None:
        raise ValueError("path is required when saving vocab")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(vocab, ensure_ascii=False, indent=2), encoding="utf-8")
