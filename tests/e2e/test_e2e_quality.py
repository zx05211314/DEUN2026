from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.quality_report import book_cache_path, per_run_cache_path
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
    run_quality,
)


class TestE2EQuality(unittest.TestCase):
    def test_t7_quality_cache(self) -> None:
        if not large_input_available():
            self.skipTest("large input not available; set E2E_LARGE_PATH")

        base_large = os.getenv("E2E_BOOK_LARGE", "book_large")
        large_src = env_path("E2E_LARGE_PATH", "novels/book_large.txt")
        input_path = ensure_input_copy(base_large, large_src)

        runs = ensure_completed_runs(book=base_large, novel_path=input_path, count=3)

        book_root = ROOT / "output" / base_large
        cache_path = book_cache_path(book_root, DEFAULT_LIMIT, DEFAULT_SAMPLE_MODE, DEFAULT_SEED)
        if cache_path.exists():
            cache_path.unlink()
        for run_id in runs:
            run_cache = per_run_cache_path(book_root, run_id, DEFAULT_LIMIT, DEFAULT_SAMPLE_MODE, DEFAULT_SEED)
            if run_cache.exists():
                run_cache.unlink()

        proc = run_quality(
            book=base_large,
            all_runs=True,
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

        for run_id in runs:
            run_cache = per_run_cache_path(book_root, run_id, DEFAULT_LIMIT, DEFAULT_SAMPLE_MODE, DEFAULT_SEED)
            self.assertTrue(run_cache.exists())

        proc = run_quality(
            book=base_large,
            all_runs=True,
            limit=DEFAULT_LIMIT,
            sample_mode=DEFAULT_SAMPLE_MODE,
            seed=DEFAULT_SEED,
            max_bytes=DEFAULT_MAX_BYTES,
            expect_ok=True,
        )
        cache_hit = parse_cache_hit(proc.stdout)
        self.assertIsNotNone(cache_hit)
        self.assertTrue(cache_hit)

        if cache_path.exists():
            cache_path.unlink()
        proc = run_quality(
            book=base_large,
            all_runs=True,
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
        runs_report = report.get("runs") if isinstance(report, dict) else []
        used_cache = [
            entry
            for entry in runs_report
            if isinstance(entry, dict)
            and isinstance(entry.get("cache"), dict)
            and entry.get("cache", {}).get("cache_hit") is True
        ]
        self.assertTrue(used_cache)

        sampling = report.get("sampling") if isinstance(report, dict) else {}
        self.assertIsInstance(sampling, dict)
        self.assertIn("artifacts", sampling)
        cache_info = report.get("cache") if isinstance(report, dict) else {}
        self.assertIn("created_at", cache_info)
        self.assertIn("key", cache_info)


if __name__ == "__main__":
    unittest.main()
