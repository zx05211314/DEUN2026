import json
import tempfile
import unittest
from pathlib import Path

from app.utils.normalize import load_metadata


class TestLoadMetadata(unittest.TestCase):
    def test_uses_chosen_run_over_root_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            book_root = root / "output" / "book"
            run1_dir = book_root / "_runs" / "run_1"
            run2_dir = book_root / "_runs" / "run_2"
            run1_dir.mkdir(parents=True, exist_ok=True)
            run2_dir.mkdir(parents=True, exist_ok=True)

            (run1_dir / "run_manifest.json").write_text(
                json.dumps(
                    {
                        "run_id": "run_1",
                        "status": "completed",
                        "end_time": "2024-01-01T00:00:00Z",
                    },
                    ensure_ascii=True,
                ),
                encoding="utf-8",
            )
            (run2_dir / "run_manifest.json").write_text(
                json.dumps(
                    {
                        "run_id": "run_2",
                        "status": "completed",
                        "default_selected_at": "2024-01-02T00:00:00Z",
                    },
                    ensure_ascii=True,
                ),
                encoding="utf-8",
            )

            metadata_path = run1_dir / "metadata.json"
            metadata_path.write_text(
                json.dumps(
                    {
                        "book": "book",
                        "status": "completed",
                        "run_id": "run_1",
                        "required_artifacts": ["items.json"],
                        "missing_required": [],
                        "artifacts": {},
                    },
                    ensure_ascii=True,
                ),
                encoding="utf-8",
            )
            (run2_dir / "metadata.json").write_text(
                json.dumps(
                    {
                        "book": "book",
                        "status": "completed",
                        "run_id": "run_2",
                        "required_artifacts": ["items.json"],
                        "missing_required": [],
                        "artifacts": {},
                    },
                    ensure_ascii=True,
                ),
                encoding="utf-8",
            )

            data = load_metadata(book_root)
            self.assertEqual(data.get("run_id"), "run_2")


if __name__ == "__main__":
    unittest.main()
