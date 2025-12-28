from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.compare_runs import cache_path_for_compare
from tests.e2e.helpers import (
    DEFAULT_LIMIT,
    DEFAULT_MAX_BYTES,
    DEFAULT_SAMPLE_MODE,
    DEFAULT_SEED,
    ensure_completed_runs,
    ensure_input_copy,
    env_path,
    large_input_available,
    parse_cache_hit,
    read_json,
    run_compare,
)


class TestE2ECompare(unittest.TestCase):
    def test_t6_compare_cache_and_sampling(self) -> None:
        if not large_input_available():
            self.skipTest("large input not available; set E2E_LARGE_PATH")

        base_large = os.getenv("E2E_BOOK_LARGE", "book_large")
        large_src = env_path("E2E_LARGE_PATH", "novels/book_large.txt")
        input_path = ensure_input_copy(base_large, large_src)

        runs = ensure_completed_runs(book=base_large, novel_path=input_path, count=2)
        run_a, run_b = runs[0], runs[1]

        book_root = ROOT / "output" / base_large
        cache_path = cache_path_for_compare(
            book_root,
            run_a,
            run_b,
            limit=DEFAULT_LIMIT,
            sample_mode=DEFAULT_SAMPLE_MODE,
            seed=DEFAULT_SEED,
            by_chapter=False,
        )
        if cache_path.exists():
            cache_path.unlink()

        proc = run_compare(
            book=base_large,
            run_a=run_a,
            run_b=run_b,
            limit=DEFAULT_LIMIT,
            sample_mode=DEFAULT_SAMPLE_MODE,
            seed=DEFAULT_SEED,
            max_bytes=DEFAULT_MAX_BYTES,
            expect_ok=True,
        )
        cache_hit = parse_cache_hit(proc.stdout)
        self.assertIsNotNone(cache_hit)
        self.assertFalse(cache_hit)
        self.assertTrue(cache_path.exists())

        report = read_json(cache_path, {})
        self.assertIsInstance(report, dict)
        sampling = report.get("sampling") if isinstance(report.get("sampling"), dict) else {}
        artifacts = sampling.get("artifacts") if isinstance(sampling.get("artifacts"), dict) else {}
        sem_info = artifacts.get("semantic_relations") if isinstance(artifacts.get("semantic_relations"), dict) else {}
        sampled = sem_info.get("sampled")
        sampled_n = sem_info.get("sampled_n")
        if os.getenv("E2E_REQUIRE_LARGE"):
            self.assertTrue(sampled)
        if isinstance(sampled_n, int):
            self.assertLessEqual(sampled_n, DEFAULT_LIMIT)

        proc = run_compare(
            book=base_large,
            run_a=run_a,
            run_b=run_b,
            limit=DEFAULT_LIMIT,
            sample_mode=DEFAULT_SAMPLE_MODE,
            seed=DEFAULT_SEED,
            max_bytes=DEFAULT_MAX_BYTES,
            expect_ok=True,
        )
        cache_hit = parse_cache_hit(proc.stdout)
        self.assertIsNotNone(cache_hit)
        self.assertTrue(cache_hit)


if __name__ == "__main__":
    unittest.main()
