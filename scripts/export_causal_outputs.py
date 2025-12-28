from __future__ import annotations

"""Export derived causal attributions and counterfactual snapshots.

This script reads an existing output directory and materializes
causal_attribution.json and counterfactuals.json as purely derived
artifacts. This module MUST NOT affect counting logic or thresholds.
"""

import argparse
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils.causal_attribution import build_causal_attribution
from app.utils.counterfactuals import (
    CounterfactualResult,
    simulate_confidence_shift,
    simulate_drop_entity,
    simulate_edge_removal,
)
from app.utils.data_loaders import load_outputs
from app.utils.interaction import InteractionUnitRecord, count_interactions
from app.utils import fs, resolver


def _serialize_attribution(pair: Tuple[str, str], unit: InteractionUnitRecord) -> Dict[str, Any]:
    attr = build_causal_attribution(unit)
    return {
        "pair": list(pair),
        "unit_id": unit.unit_id,
        "count": unit.count,
        "final_confidence": unit.final_confidence,
        "bucket": attr.confidence_bucket,
        "edges": [
            {"source_type": e.source_type, "source_id": e.source_id, "weight": e.weight} for e in attr.edges
        ],
        "diagnostics": attr.diagnostics,
    }


def _serialize_cf(
    pair: Tuple[str, str], unit: InteractionUnitRecord, scenario: str, result: CounterfactualResult
) -> Dict[str, Any]:
    return {
        "pair": list(pair),
        "unit_id": unit.unit_id,
        "scenario": scenario,
        "verdict": result.verdict,
        "delta": result.delta,
        "before_bucket": result.before.confidence_bucket,
        "after_bucket": result.after.confidence_bucket,
    }


def export_causal(book_dir: Path, mode: str = "binary", min_confidence: float = 0.0, shift_delta: float = -0.1) -> None:
    outputs = load_outputs(book_dir)
    sem_filtered = outputs.get("semantic_relations") or []

    pair_counts, _, diagnostics = count_interactions(
        sem_filtered, mode=mode, min_confidence=min_confidence, collect_traces=True
    )

    attributions: List[Dict[str, Any]] = []
    counterfactuals: List[Dict[str, Any]] = []

    for pair, units in diagnostics.get("pair_units", {}).items():
        for unit in units:
            attributions.append(_serialize_attribution(pair, unit))

            # Limit scenarios to keep derived outputs compact.
            for entity in {unit.a, unit.b}:
                if entity:
                    drop_result = simulate_drop_entity(unit, entity)
                    counterfactuals.append(_serialize_cf(pair, unit, f"drop:{entity}", drop_result))

            # Use the first edge (if present) for a deterministic edge-removal scenario.
            first_attr = build_causal_attribution(unit)
            if first_attr.edges:
                edge_id = f"{first_attr.edges[0].source_type}:{first_attr.edges[0].source_id}"
                removal_result = simulate_edge_removal(unit, edge_id)
                counterfactuals.append(_serialize_cf(pair, unit, f"edge_remove:{edge_id}", removal_result))

            # One bounded confidence-shift scenario.
            shift_result = simulate_confidence_shift(unit, shift_delta)
            counterfactuals.append(_serialize_cf(pair, unit, f"confidence_shift:{shift_delta}", shift_result))

    attribution_payload = {
        "mode": mode,
        "min_confidence": min_confidence,
        "pairs": len(pair_counts),
        "units": len(attributions),
        "attributions": attributions,
    }

    cf_payload = {
        "mode": mode,
        "min_confidence": min_confidence,
        "shift_delta": shift_delta,
        "cases": len(counterfactuals),
        "counterfactuals": counterfactuals,
    }

    attribution_path = book_dir / "causal_attribution.json"
    cf_path = book_dir / "counterfactuals.json"
    attribution_path.write_text(json.dumps(attribution_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    cf_path.write_text(json.dumps(cf_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Wrote {len(attributions)} attributions to {attribution_path}")
    print(f"Wrote {len(counterfactuals)} counterfactuals to {cf_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export derived causal attribution outputs.")
    parser.add_argument("output_dir", help="Path to output/<book> directory containing semantic_relations.json")
    parser.add_argument("--mode", default="binary", choices=["binary", "occurrence"], help="Counting mode for units")
    parser.add_argument("--min-confidence", type=float, default=0.0, help="Confidence threshold used for counting")
    parser.add_argument("--shift-delta", type=float, default=-0.1, help="Confidence delta to simulate")
    args = parser.parse_args()

    input_path = Path(args.output_dir)
    book_root = resolver.resolve_book_dir(input_path)
    if not fs.exists(book_root):
        raise SystemExit(f"output directory not found: {book_root}")
    run_id = resolver.resolve_run_id(input_path)
    if run_id:
        book_dir = resolver.run_artifacts_dir(book_root, run_id)
    else:
        resolved = resolver.choose_run(book_root, prefer="default")
        if resolved.mode == "runs" and resolved.run_id:
            book_dir = resolver.run_artifacts_dir(book_root, resolved.run_id)
        else:
            book_dir = book_root
    if not fs.exists(book_dir):
        raise SystemExit(f"artifacts directory not found: {book_dir}")

    export_causal(
        book_dir=book_dir,
        mode=args.mode,
        min_confidence=args.min_confidence,
        shift_delta=args.shift_delta,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
