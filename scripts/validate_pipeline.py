"""Validate pipeline outputs and report basic stats for output/<book>."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from pprint import pprint
from typing import Any, Dict, List

from app.utils import fs, resolver

OUTPUT_FILES = [
    "items.json",
    "relations.json",
    "relations_with_context.json",
    "inferred_relations.json",
    "semantic_relations.json",
]

REQUIRED_FIELDS = {
    "items.json": ["name", "score"],
    "relations.json": ["character", "item", "verb", "sentence"],
    "relations_with_context.json": ["character", "item", "verb", "sentence", "context_before", "context_after"],
    "inferred_relations.json": ["character", "item", "verb", "action_type"],
    "semantic_relations.json": ["character", "item", "verb", "mission_type", "emotion"],
}

OPTIONAL_FIELDS = {
    "inferred_relations.json": ["power_level", "exclusive"],
}

OPTIONAL_FIELD_TYPES = {
    "inferred_relations.json": {
        "power_level": "number",
        "exclusive": bool,
    },
}


def _is_missing(value: Any) -> bool:
    return value is None or value == ""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_records(
    records: List[Dict[str, Any]],
    *,
    required_fields: List[str],
    optional_fields: List[str] | None = None,
    optional_types: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    missing_required: Dict[str, int] = {field: 0 for field in required_fields}
    missing_optional: Dict[str, int] = {field: 0 for field in (optional_fields or [])}
    type_warnings: List[str] = []
    optional_types = optional_types or {}

    for entry in records:
        for field in required_fields:
            if _is_missing(entry.get(field)):
                missing_required[field] += 1
        for field in optional_fields or []:
            value = entry.get(field)
            if _is_missing(value):
                missing_optional[field] += 1
                continue
            expected = optional_types.get(field)
            if expected == "number":
                if not _is_number(value):
                    type_warnings.append(f"{field} expects number but got {type(value).__name__}")
            elif expected and not isinstance(value, expected):
                type_warnings.append(
                    f"{field} expects {getattr(expected, '__name__', str(expected))} but got {type(value).__name__}"
                )

    return {
        "missing_required": missing_required,
        "missing_optional": missing_optional,
        "type_warnings": type_warnings,
    }


def validate_file(
    path: Path,
    required_fields: list[str],
    optional_fields: list[str] | None = None,
    optional_types: Dict[str, Any] | None = None,
) -> None:
    if not fs.exists(path):
        print(f"[ERROR] File not found: {path}")
        return

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Failed to parse {path}: {exc}")
        return

    if not isinstance(data, list):
        print(f"[ERROR] Expected list in {path} but got {type(data).__name__}")
        return

    print(f"\nValidating: {path} ({len(data)} records)")
    empty_counter = Counter()
    value_counter = defaultdict(Counter)

    for entry in data:
        for field in required_fields:
            value = entry.get(field, "")
            if value is None or value == "":
                empty_counter[field] += 1
            else:
                value_counter[field][str(value)] += 1

    for field in required_fields:
        print(f" - {field}: {len(value_counter[field])} unique, {empty_counter[field]} empty")

    result = _validate_records(
        data,
        required_fields=required_fields,
        optional_fields=optional_fields,
        optional_types=optional_types,
    )
    missing_required = {k: v for k, v in result["missing_required"].items() if v > 0}
    missing_optional = {k: v for k, v in result["missing_optional"].items() if v > 0}
    if missing_required:
        print("[ERROR] Missing required fields:")
        for field, count in missing_required.items():
            print(f" - {field}: {count}")
    if missing_optional:
        print("[WARN] Missing optional fields:")
        for field, count in missing_optional.items():
            print(f" - {field}: {count}")
    for warning in result["type_warnings"]:
        print(f"[WARN] {warning}")

    if "action_type" in value_counter:
        print("Action type distribution:")
        pprint(value_counter["action_type"].most_common())
    if "emotion" in value_counter:
        print("Emotion distribution:")
        pprint(value_counter["emotion"].most_common())
    if "mission_type" in value_counter:
        print("Mission type distribution:")
        pprint(value_counter["mission_type"].most_common())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=None, help="Path to output/<book> directory")
    parser.add_argument("--book-name", type=str, default=None, help="Book name under output/")
    args = parser.parse_args()

    if not args.output_dir and not args.book_name:
        parser.error("one of --output-dir or --book-name is required")

    output_dir = args.output_dir if args.output_dir else Path("output") / args.book_name
    if not fs.exists(output_dir):
        print(f"[ERROR] output directory does not exist: {output_dir}")
        return
    book_root = resolver.resolve_book_dir(output_dir)
    run_id = resolver.resolve_run_id(output_dir)
    if run_id:
        output_dir = resolver.run_artifacts_dir(book_root, run_id)
    else:
        resolved = resolver.choose_run(book_root, prefer="default")
        if resolved.mode == "runs" and resolved.run_id:
            output_dir = resolver.run_artifacts_dir(book_root, resolved.run_id)
        else:
            output_dir = book_root
    if not fs.exists(output_dir):
        print(f"[ERROR] artifacts directory does not exist: {output_dir}")
        return

    print("Pipeline validation")
    for filename in OUTPUT_FILES:
        file_path = output_dir / filename
        validate_file(
            file_path,
            REQUIRED_FIELDS.get(filename, []),
            OPTIONAL_FIELDS.get(filename, []),
            OPTIONAL_FIELD_TYPES.get(filename, {}),
        )


if __name__ == "__main__":
    main()
