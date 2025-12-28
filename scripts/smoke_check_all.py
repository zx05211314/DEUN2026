from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.clean_output import clean_book_output
from app.utils.validate_outputs import validate_outputs


def _run(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    label: str | None = None,
    ok_label: str | None = None,
) -> None:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    display = label or " ".join(cmd)
    ok_display = ok_label or display
    print(f"Running: {display}")
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env)
    if proc.returncode != 0:
        print(f"FAIL: {display} (exit={proc.returncode})")
        raise SystemExit(proc.returncode or 1)
    print(f"OK: {ok_display}")


def _write_sample_text(path: Path) -> None:
    sample = (
        "Chapter 1\n"
        "John met Alice in the market.\n"
        "Alice carried a basket of apples.\n"
        "John asked about the price of fruit.\n"
        "A vendor smiled and offered a discount.\n"
        "Alice thanked the vendor and paid.\n"
        "John promised to cook dinner.\n"
        "They walked home through the park.\n"
        "A dog barked at the birds.\n"
        "Alice laughed at the chase.\n"
        "John told a story about his childhood.\n"
        "\n"
        "Chapter 2\n"
        "At home, John washed the apples.\n"
        "Alice prepared the stove.\n"
        "The soup simmered on low heat.\n"
        "John added salt and pepper.\n"
        "Alice tasted the soup and nodded.\n"
        "They invited Bob to join them.\n"
        "Bob arrived with fresh bread.\n"
        "Everyone shared the meal.\n"
        "Alice spoke about her plans.\n"
        "John agreed to help tomorrow.\n"
    )
    path.write_text(sample, encoding="utf-8")


def main() -> None:
    _run([sys.executable, "-m", "compileall", "."], cwd=ROOT, label="compileall")
    _run(
        [sys.executable, "-m", "scripts.smoke_check_ui_contract"],
        cwd=ROOT,
        label="scripts.smoke_check_ui_contract",
        ok_label="smoke_check_ui_contract",
    )
    _run(
        [sys.executable, "-m", "scripts.smoke_manifest_health"],
        cwd=ROOT,
        label="scripts.smoke_manifest_health",
        ok_label="smoke_manifest_health",
    )
    _run(
        [sys.executable, "-m", "scripts.smoke_phase1"],
        cwd=ROOT,
        label="scripts.smoke_phase1",
        ok_label="smoke_phase1",
    )
    _run(
        [sys.executable, "-m", "scripts.smoke_ui"],
        cwd=ROOT,
        label="scripts.smoke_ui",
        ok_label="smoke_ui",
    )
    _run(
        [sys.executable, "-m", "scripts.smoke_phase5"],
        cwd=ROOT,
        label="scripts.smoke_phase5",
        ok_label="smoke_phase5",
    )

    book_name = "SMOKE_TEST"
    clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)

    with tempfile.TemporaryDirectory() as tmp:
        novel_path = Path(tmp) / "smoke.txt"
        _write_sample_text(novel_path)
        _run(
            [
                sys.executable,
                "-m",
                "scripts.run_pipeline",
                "--preset",
                "mvp",
                "--book-name",
                book_name,
                "--novel-path",
                str(novel_path),
                "--limit-chapters",
                "2",
                "--limit-sentences",
                "50",
                "--skip-hybrid",
                "--skip-zero-shot-task",
                "--skip-zero-shot-action",
                "--skip-zero-shot-emotion",
                "--skip-zero-shot-emotion-strength",
                "--skip-emotion-strength",
            ],
            cwd=ROOT,
        )

    ok, issues, stats = validate_outputs(str(ROOT / "output" / book_name))
    if not ok:
        print("[smoke_check_all] output validation failed")
        print(stats)
        for issue in issues[:50]:
            print(f"- {issue}")
        raise SystemExit(1)

    clean_book_output(book_name, wipe_legacy=True, wipe_runs=True)
    print("OK: smoke_check_all")
    raise SystemExit(0)


if __name__ == "__main__":
    main()
