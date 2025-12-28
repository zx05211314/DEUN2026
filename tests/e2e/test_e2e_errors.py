from __future__ import annotations

import os
import sys
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.utils import resolver
from tests.e2e.helpers import (
    completed_runs,
    default_run_id,
    ensure_input_copy,
    env_path,
    list_runs,
    load_job,
    load_metadata,
    normalize_error_type,
    run_pipeline,
)


class TestE2EErrors(unittest.TestCase):
    def test_t2_data_error(self) -> None:
        base_small = os.getenv("E2E_BOOK_SMALL", "book_small")
        book = f"{base_small}_data_error"
        small_src = env_path("E2E_SMALL_PATH", "novels/book_small.txt")
        input_path = ensure_input_copy(book, small_src)

        run_pipeline(book=book, novel_path=input_path, expect_ok=True)
        completed = completed_runs(book)
        self.assertTrue(completed)
        completed_run = completed[0]

        run_id = f"e2e_data_{uuid.uuid4().hex[:8]}"
        run_pipeline(
            book=book,
            novel_path=input_path,
            extra_args=["--to-stage", "40_inference", "--run-id", run_id],
            expect_ok=True,
        )
        inferred_path = ROOT / "output" / book / "_runs" / run_id / "artifacts" / "inferred_relations.json"
        self.assertTrue(inferred_path.exists())
        inferred_path.write_text("{bad json", encoding="utf-8")
        run_pipeline(
            book=book,
            novel_path=input_path,
            extra_args=[
                "--from-stage",
                "50_semantic",
                "--to-stage",
                "50_semantic",
                "--force-stage",
                "50_semantic",
                "--run-id",
                run_id,
            ],
            expect_ok=False,
        )

        self.assertEqual(default_run_id(book), completed_run)
        failed_run = run_id
        job = load_job(book, failed_run)
        self.assertEqual(job.get("status"), "failed")

        errors = job.get("errors") if isinstance(job.get("errors"), list) else []
        self.assertTrue(errors)
        err_type = normalize_error_type(errors[0].get("type"))
        self.assertEqual(err_type, "DATA")

        metadata = load_metadata(book, run_id=failed_run)
        summary = metadata.get("error_summary") if isinstance(metadata.get("error_summary"), list) else []
        self.assertTrue(summary)
        summary_type = normalize_error_type(summary[0].get("type"))
        self.assertEqual(summary_type, "DATA")

        book_dir = ROOT / "output" / book
        res = resolver.choose_run(book_dir, prefer="default", allow_failed_default=True)
        self.assertEqual(res.reason, "using_default")
        self.assertFalse(res.warnings)

        res = resolver.choose_run(book_dir, prefer="default", allow_failed_default=False)
        self.assertEqual(res.reason, "using_default")
        self.assertEqual(res.selected.run_id if res.selected else None, completed_run)

    def test_t3_system_error(self) -> None:
        base_small = os.getenv("E2E_BOOK_SMALL", "book_small")
        book = f"{base_small}_system_error"
        missing_path = ROOT / "novels" / "__missing_input__.txt"
        if missing_path.exists():
            missing_path.unlink()

        run_pipeline(book=book, novel_path=missing_path, expect_ok=False)

        runs = list_runs(book)
        self.assertTrue(runs)
        failed_run = runs[0]["run_id"]
        job = load_job(book, failed_run)
        self.assertEqual(job.get("status"), "failed")

        errors = job.get("errors") if isinstance(job.get("errors"), list) else []
        self.assertTrue(errors)
        err_type = normalize_error_type(errors[0].get("type"))
        self.assertEqual(err_type, "SYSTEM")

        metadata = load_metadata(book, run_id=failed_run)
        summary = metadata.get("error_summary") if isinstance(metadata.get("error_summary"), list) else []
        self.assertTrue(summary)
        summary_type = normalize_error_type(summary[0].get("type"))
        self.assertEqual(summary_type, "SYSTEM")

    def test_t4_schema_error(self) -> None:
        base_small = os.getenv("E2E_BOOK_SMALL", "book_small")
        book = f"{base_small}_schema_error"
        small_src = env_path("E2E_SMALL_PATH", "novels/book_small.txt")
        input_path = ensure_input_copy(book, small_src)

        run_pipeline(
            book=book,
            novel_path=input_path,
            extra_args=["--to-stage", "20_relations", "--validate-strict"],
            expect_ok=False,
        )

        runs = list_runs(book)
        self.assertTrue(runs)
        failed_run = runs[0]["run_id"]
        job = load_job(book, failed_run)
        self.assertEqual(job.get("status"), "failed")

        errors = job.get("errors") if isinstance(job.get("errors"), list) else []
        self.assertTrue(errors)
        err_type = normalize_error_type(errors[0].get("type"))
        self.assertEqual(err_type, "SCHEMA")

        metadata = load_metadata(book, run_id=failed_run)
        summary = metadata.get("error_summary") if isinstance(metadata.get("error_summary"), list) else []
        self.assertTrue(summary)
        summary_type = normalize_error_type(summary[0].get("type"))
        self.assertEqual(summary_type, "SCHEMA")


if __name__ == "__main__":
    unittest.main()
