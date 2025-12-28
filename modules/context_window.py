"""Enrich relations with surrounding context sentences."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Dict, List


def enrich_with_context(relations: List[Dict], chapter_sentences: Dict[str, List[str]], window_size: int = 1) -> List[Dict]:
    """Add context_before/context_after around each relation sentence."""
    enriched: List[Dict] = []
    for rel in relations:
        chapter = rel.get("chapter")
        sentence = rel.get("sentence")
        if not chapter or not sentence:
            continue
        sentences = chapter_sentences.get(chapter)
        if not sentences:
            continue
        try:
            idx = sentences.index(sentence)
        except ValueError:
            continue
        before = sentences[max(0, idx - window_size) : idx]
        after = sentences[idx + 1 : idx + 1 + window_size]
        rel = dict(rel)
        rel["context_before"] = before
        rel["context_after"] = after
        enriched.append(rel)
    return enriched


def main():
    """Standalone runner for context enrichment."""
    ROOT = Path(__file__).resolve().parents[1]
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from modules.parser import parse_novel

    import argparse

    parser = argparse.ArgumentParser(description="Enrich relations with surrounding context.")
    parser.add_argument("--relations-path", type=Path, required=True)
    parser.add_argument("--novel-path", type=Path, required=True)
    parser.add_argument("--output-path", type=Path, required=True)
    parser.add_argument("--window-size", type=int, default=1)
    parser.add_argument("--limit-chapters", type=int, default=None)
    parser.add_argument("--limit-sentences", type=int, default=None)
    args = parser.parse_args()

    rel_path = Path(args.relations_path)
    try:
        relations = json.loads(rel_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Missing artifact: {rel_path}") from exc
    except Exception as exc:
        raise RuntimeError(f"Failed to load {rel_path}: {exc}") from exc

    chapters_full = parse_novel(str(args.novel_path))
    limited: Dict[str, List[str]] = {}
    for idx, (k, v) in enumerate(chapters_full.items()):
        if args.limit_chapters is not None and idx >= args.limit_chapters:
            break
        limited[k] = v if args.limit_sentences is None else v[: args.limit_sentences]

    enriched = enrich_with_context(relations, limited, window_size=args.window_size)

    out_path = Path(args.output_path)
    out_path.write_text(json.dumps(enriched, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(enriched)} enriched relations to {out_path}")


if __name__ == "__main__":
    main()
