import json
import tempfile
import unittest
from pathlib import Path

from scripts import job_runner


class TestJobStatusMapping(unittest.TestCase):
    def test_map_manifest_status(self) -> None:
        self.assertEqual(job_runner.map_manifest_status_to_job_status("completed"), "succeeded")
        self.assertEqual(job_runner.map_manifest_status_to_job_status("success"), "succeeded")
        self.assertEqual(job_runner.map_manifest_status_to_job_status("partial"), "partial")
        self.assertEqual(job_runner.map_manifest_status_to_job_status("failed"), "failed")
        self.assertEqual(job_runner.map_manifest_status_to_job_status("canceled"), "canceled")
        self.assertIsNone(job_runner.map_manifest_status_to_job_status("unknown"))

    def test_resolve_job_status_uses_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            book_root = root / "output" / "book"
            run_dir = book_root / "_runs" / "run_1"
            run_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = run_dir / "run_manifest.json"
            manifest_path.write_text(
                json.dumps({"status": "partial", "job_id": 42}, ensure_ascii=True),
                encoding="utf-8",
            )

            status = job_runner._resolve_job_status(
                book_root,
                42,
                run_id=None,
                fallback_status="succeeded",
            )
            self.assertEqual(status, "partial")


if __name__ == "__main__":
    unittest.main()
