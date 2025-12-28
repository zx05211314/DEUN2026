"""Generate summary reports and charts from pipeline outputs."""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, List

import matplotlib.pyplot as plt

from app.utils import fs, resolver


def load_json(path: Path):
    if not fs.exists(path):
        return []
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []


def summarize_items(items: List[Dict]) -> Dict:
    type_counter = Counter()
    attr_counter = Counter()
    for it in items:
        if it.get("type"):
            type_counter[it["type"]] += 1
        for att in it.get("attribute", []):
            attr_counter[att] += 1
    return {"total": len(items), "types": type_counter, "attributes": attr_counter}


def summarize_relations(relations: List[Dict]) -> Dict:
    by_char = defaultdict(Counter)
    by_item = defaultdict(Counter)
    action_counter = Counter()
    for r in relations:
        c = r.get("character", "")
        i = r.get("item", "")
        a = r.get("action_type", "unknown")
        if c and a:
            by_char[c][a] += 1
        if i and c:
            by_item[i][c] += 1
        action_counter[a] += 1
    return {"action_counter": action_counter, "by_char": by_char, "by_item": by_item}


def summarize_semantic(semantic_rel: List[Dict]) -> Dict:
    mission_counter = Counter()
    emotion_counter = Counter()
    strength_counter = Counter()
    for r in semantic_rel:
        mission_counter[r.get("mission_type", "unknown")] += 1
        emotion_counter[r.get("emotion", "unknown")] += 1
        strength_counter[r.get("emotion_strength", "unknown")] += 1
    return {"mission": mission_counter, "emotion": emotion_counter, "emotion_strength": strength_counter}


def export_counter_map(counter_map: Dict, path: Path, fieldnames=("key", "count")):
    import csv

    rows = []
    for k, v in counter_map.items():
        rows.append({fieldnames[0]: k, fieldnames[1]: v})
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def save_bar(counter: Counter, title: str, fname: Path):
    if not counter:
        return
    labels, values = zip(*counter.most_common())
    plt.figure(figsize=(8, 4))
    plt.bar(labels, values)
    plt.title(title)
    plt.xticks(rotation=30, ha="right")
    plt.tight_layout()
    fname.parent.mkdir(exist_ok=True, parents=True)
    plt.savefig(fname, dpi=200)
    plt.close()


def save_pie(counter: Counter, title: str, fname: Path):
    if not counter:
        return
    labels, values = zip(*counter.most_common())
    plt.figure(figsize=(6, 6))
    plt.pie(values, labels=labels, autopct="%1.1f%%")
    plt.title(title)
    fname.parent.mkdir(exist_ok=True, parents=True)
    plt.savefig(fname, dpi=200)
    plt.close()


def save_hist(values: List[float], title: str, fname: Path):
    if not values:
        return
    plt.figure(figsize=(6, 4))
    plt.hist(values, bins=10, range=(0, 1))
    plt.title(title)
    plt.xlabel("confidence")
    plt.ylabel("count")
    fname.parent.mkdir(exist_ok=True, parents=True)
    plt.tight_layout()
    plt.savefig(fname, dpi=200)
    plt.close()


def main(output_dir: Path, by_character: bool = False, by_item: bool = False):
    if not fs.exists(output_dir):
        print(f"[ERROR] output directory does not exist: {output_dir}")
        return
    book_root = resolver.resolve_book_dir(output_dir)
    run_id = resolver.resolve_run_id(output_dir)
    if run_id:
        artifacts_dir = resolver.run_artifacts_dir(book_root, run_id)
    else:
        resolved = resolver.choose_run(book_root, prefer="default")
        if resolved.mode == "runs" and resolved.run_id:
            artifacts_dir = resolver.run_artifacts_dir(book_root, resolved.run_id)
        else:
            artifacts_dir = book_root
    if not fs.exists(artifacts_dir):
        print(f"[ERROR] artifacts directory does not exist: {artifacts_dir}")
        return

    items = load_json(artifacts_dir / "items.json")
    inferred = load_json(artifacts_dir / "inferred_relations.json")
    semantic_rel = load_json(artifacts_dir / "semantic_relations.json")

    report = {
        "items": summarize_items(items),
        "relations": summarize_relations(inferred),
        "semantic": summarize_semantic(semantic_rel),
    }

    (artifacts_dir / "items_summary.json").write_text(
        json.dumps(report["items"], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    rel_summary = {"action_counter": {k: v for k, v in report["relations"]["action_counter"].items()}}
    if by_character:
        rel_summary["by_character"] = {k: dict(v) for k, v in report["relations"]["by_char"].items()}
    if by_item:
        rel_summary["by_item"] = {k: dict(v) for k, v in report["relations"]["by_item"].items()}
    (artifacts_dir / "relations_summary.json").write_text(
        json.dumps(rel_summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (artifacts_dir / "semantic_summary.json").write_text(
        json.dumps(
            {
                "mission": {k: v for k, v in report["semantic"]["mission"].items()},
                "emotion": {k: v for k, v in report["semantic"]["emotion"].items()},
                "emotion_strength": {k: v for k, v in report["semantic"]["emotion_strength"].items()},
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    export_counter_map(report["relations"]["action_counter"], artifacts_dir / "action_type_counts.csv", ("action_type", "count"))
    export_counter_map(report["semantic"]["mission"], artifacts_dir / "mission_counts.csv", ("mission_type", "count"))
    export_counter_map(report["semantic"]["emotion"], artifacts_dir / "emotion_counts.csv", ("emotion", "count"))
    export_counter_map(
        report["semantic"]["emotion_strength"],
        artifacts_dir / "emotion_strength_counts.csv",
        ("emotion_strength", "count"),
    )

    charts_dir = artifacts_dir / "charts"
    save_bar(report["relations"]["action_counter"], "Action Type", charts_dir / "action_type_bar.png")
    save_bar(report["semantic"]["mission"], "Mission Type", charts_dir / "mission_bar.png")
    save_bar(report["semantic"]["emotion"], "Emotion", charts_dir / "emotion_bar.png")
    save_bar(report["semantic"]["emotion_strength"], "Emotion Strength", charts_dir / "emotion_strength_bar.png")

    save_pie(report["semantic"]["mission"], "Mission Type", charts_dir / "mission_pie.png")
    save_pie(report["semantic"]["emotion"], "Emotion", charts_dir / "emotion_pie.png")
    save_pie(report["semantic"]["emotion_strength"], "Emotion Strength", charts_dir / "emotion_strength_pie.png")

    confidences = [float(r.get("action_confidence", 0) or 0) for r in inferred if r.get("action_confidence") is not None]
    save_hist(confidences, "Action Confidence", charts_dir / "confidence_histogram.png")

    print("Report outputs written:")
    print(f"- {artifacts_dir / 'items_summary.json'}")
    print(f"- {artifacts_dir / 'relations_summary.json'}")
    print(f"- {artifacts_dir / 'semantic_summary.json'}")
    print(f"- {artifacts_dir / 'action_type_counts.csv'}")
    print(f"- {artifacts_dir / 'mission_counts.csv'}")
    print(f"- {artifacts_dir / 'emotion_counts.csv'}")
    print(f"- {artifacts_dir / 'emotion_strength_counts.csv'}")
    print(f"- charts under {charts_dir}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=None, help="Path to output/<book> directory")
    parser.add_argument("--book-name", type=str, default=None, help="Book name under output/")
    parser.add_argument("--by-character", action="store_true", help="Include by-character relation summaries")
    parser.add_argument("--by-item", action="store_true", help="Include by-item relation summaries")
    args = parser.parse_args()

    if not args.output_dir and not args.book_name:
        parser.error("one of --output-dir or --book-name is required")

    resolved_output_dir = args.output_dir if args.output_dir else Path("output") / args.book_name
    main(resolved_output_dir, by_character=args.by_character, by_item=args.by_item)
