"""
Build a simple mission timeline from semantic_relations.json.

Output fields:
[
  {"chapter": "...", "time": "...", "character": "...", "mission": "...", "sentence": "..."}
]
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Dict

from app.utils.errors import SchemaValidationError


def extract_mission_timeline(semantic_path: Path, output_path: Path) -> List[Dict[str, str]]:
    try:
        data = json.loads(semantic_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Missing artifact: {semantic_path}") from exc
    except json.JSONDecodeError as exc:
        raise exc
    except Exception as exc:
        raise RuntimeError(f"Failed to load {semantic_path}: {exc}") from exc
    if not isinstance(data, list):
        raise SchemaValidationError(f"Expected list in {semantic_path}, got {type(data).__name__}")

    timeline: List[Dict[str, str]] = []
    for row in data:
        mission = row.get("mission_type") or ""
        if not mission or mission == "未知":
            continue
        timeline.append(
            {
                "chapter": row.get("chapter") or "",
                "time": row.get("time") or "",
                "character": row.get("character") or row.get("subject") or "",
                "mission": mission,
                "sentence": row.get("sentence") or "",
            }
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    return timeline


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Build mission timeline from semantic relations.")
    parser.add_argument("--input-path", type=Path, required=True)
    parser.add_argument("--output-path", type=Path, required=True)
    args = parser.parse_args()

    tl = extract_mission_timeline(args.input_path, args.output_path)
    print(f"[mission_timeline] saved {len(tl)} rows -> {args.output_path}")
