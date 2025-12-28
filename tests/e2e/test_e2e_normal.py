from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import resolver
from tests.e2e.helpers import (
    default_run_id,
    ensure_input_copy,
    env_path,
    load_job,
    load_metadata,
    run_pipeline,
    run_replay,
)


class TestE2ENormal(unittest.TestCase):
    def test_t1_normal_run(self) -> None:
        base_small = os.getenv("E2E_BOOK_SMALL", "book_small")
        small_src = env_path("E2E_SMALL_PATH", "novels/book_small.txt")
        input_path = ensure_input_copy(base_small, small_src)

        run_pipeline(book=base_small, novel_path=input_path, expect_ok=True)

        run_id = default_run_id(base_small)
        job = load_job(base_small, run_id)
        self.assertEqual(job.get("status"), "completed")

        metadata = load_metadata(base_small, run_id=run_id)
        self.assertEqual(metadata.get("run_id"), run_id)
        artifacts = metadata.get("artifacts")
        self.assertIsInstance(artifacts, dict)
        for entry in artifacts.values():
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if entry.get("exists") and isinstance(path, str):
                self.assertIn(f"_runs/{run_id}/", path.replace("\\", "/"))

        book_dir = ROOT / "output" / base_small
        res = resolver.choose_run(book_dir, prefer="default")
        self.assertEqual(res.reason, "using_default")
        self.assertEqual(res.selected.run_id if res.selected else None, run_id)
        self.assertFalse(res.warnings)

    def test_t5_replay(self) -> None:
        base_small = os.getenv("E2E_BOOK_SMALL", "book_small")
        book = f"{base_small}_replay"
        small_src = env_path("E2E_SMALL_PATH", "novels/book_small.txt")
        input_path = ensure_input_copy(book, small_src)

        run_pipeline(book=book, novel_path=input_path, expect_ok=True)
        run_a = default_run_id(book)
        job_a = load_job(book, run_a)

        run_replay(book=book, run_id=run_a, expect_ok=True)
        run_b = default_run_id(book)
        job_b = load_job(book, run_b)

        self.assertNotEqual(run_a, run_b)
        self.assertEqual(job_b.get("replay_of"), run_a)
        self.assertEqual(job_b.get("input", {}).get("sha256"), job_a.get("input", {}).get("sha256"))

        snapshot_rel = job_a.get("input", {}).get("snapshot_path")
        if not snapshot_rel:
            self.skipTest("snapshot_path missing; cannot validate mismatch replay")
        snapshot_path = ROOT / "output" / book / "_runs" / run_a / snapshot_rel
        if not snapshot_path.exists():
            self.skipTest("snapshot file missing; cannot validate mismatch replay")

        snapshot_path.write_text(snapshot_path.read_text(encoding="utf-8", errors="ignore") + "\nX", encoding="utf-8")
        run_replay(book=book, run_id=run_a, allow_mismatch=True, expect_ok=True)
        run_c = default_run_id(book)
        job_c = load_job(book, run_c)

        mismatch_flag = job_c.get("input_mismatch")
        input_info = job_c.get("input") if isinstance(job_c.get("input"), dict) else {}
        hash_mismatch = input_info.get("hash_mismatch")
        self.assertTrue(bool(mismatch_flag or hash_mismatch))


if __name__ == "__main__":
    unittest.main()
