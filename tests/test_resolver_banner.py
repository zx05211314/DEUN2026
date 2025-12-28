import unittest
from pathlib import Path

from app.utils import resolver


class TestResolverBanner(unittest.TestCase):
    def _result(self, status: str) -> resolver.ResolveResult:
        selected = resolver.SelectedRun(
            run_id="run_1",
            run_dir=Path("output/book/_runs/run_1"),
            status=status,
        )
        return resolver.ResolveResult(
            mode="runs",
            selected=selected,
            reason="explicit",
            warnings=[],
        )

    def test_completed_ok(self) -> None:
        level, message = resolver.format_resolve_banner(self._result("completed"))
        self.assertEqual(level, "ok")
        self.assertIn("Using explicit run", message)

    def test_partial_warn(self) -> None:
        level, message = resolver.format_resolve_banner(self._result("partial"))
        self.assertEqual(level, "warn")
        self.assertIn("partial", message)

    def test_failed_error(self) -> None:
        level, message = resolver.format_resolve_banner(self._result("failed"))
        self.assertEqual(level, "error")
        self.assertIn("failed", message)

    def test_canceled_info(self) -> None:
        level, message = resolver.format_resolve_banner(self._result("canceled"))
        self.assertEqual(level, "info")
        self.assertIn("canceled", message)


if __name__ == "__main__":
    unittest.main()
