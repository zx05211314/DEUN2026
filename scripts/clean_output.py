from __future__ import annotations

import argparse
from pathlib import Path

from app.utils import fs, resolver

ROOT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT_DIR / "output"


def _wipe_legacy_json_files(book_dir: Path) -> None:
    for path in book_dir.glob("*.json"):
        try:
            path.unlink()
        except Exception as exc:
            print(f"[clean_output] failed to remove {path}: {exc}")


def clean_book_output(
    book_name: str,
    *,
    recreate: bool = True,
    wipe_legacy: bool = False,
    wipe_runs: bool = True,
) -> Path:
    """Clear run outputs for a book while keeping the book directory."""
    book_dir = resolver.book_dir(OUTPUT_DIR, book_name)
    if fs.exists(book_dir):
        if wipe_runs:
            resolver.wipe_book_runs(book_dir)
            latest_path = resolver.latest_run_id_path(book_dir)
            if latest_path.exists():
                latest_path.unlink(missing_ok=True)
        if wipe_legacy:
            _wipe_legacy_json_files(book_dir)
    if recreate:
        book_dir.mkdir(parents=True, exist_ok=True)
    print(f"[clean_output] cleaned: {book_dir}")
    return book_dir


def clean_all_books(*, wipe_legacy: bool = False, wipe_runs: bool = True) -> None:
    """Clear run outputs for all books under output/."""
    if not fs.exists(OUTPUT_DIR):
        print(f"[clean_output] missing output dir: {OUTPUT_DIR}")
        return
    for sub in OUTPUT_DIR.iterdir():
        if not fs.is_dir(sub):
            continue
        try:
            if wipe_runs:
                resolver.wipe_book_runs(sub)
                latest_path = resolver.latest_run_id_path(sub)
                if latest_path.exists():
                    latest_path.unlink(missing_ok=True)
            if wipe_legacy:
                _wipe_legacy_json_files(sub)
            print(f"[clean_output] cleaned: {sub}")
        except Exception as exc:
            print(f"[clean_output] skip locked book: {sub} ({exc})")


def main() -> None:
    parser = argparse.ArgumentParser(description="Clean output book directories.")
    parser.add_argument("--book-name", type=str, help="Target book name (output/<book-name>)")
    parser.add_argument("--all-books", action="store_true", help="Clean output runs for all books")
    parser.add_argument("--wipe-legacy", action="store_true", help="Also remove root-level legacy JSON outputs")
    parser.add_argument(
        "--wipe-runs",
        dest="wipe_runs",
        action="store_true",
        default=True,
        help="Wipe run outputs (default)",
    )
    parser.add_argument(
        "--no-wipe-runs",
        dest="wipe_runs",
        action="store_false",
        help="Skip wiping run outputs",
    )
    parser.add_argument("--no-recreate", action="store_true", help="Do not recreate the book directory")
    args = parser.parse_args()

    if args.all_books:
        clean_all_books(wipe_legacy=args.wipe_legacy, wipe_runs=args.wipe_runs)
    elif args.book_name:
        clean_book_output(
            args.book_name,
            recreate=not args.no_recreate,
            wipe_legacy=args.wipe_legacy,
            wipe_runs=args.wipe_runs,
        )
    else:
        parser.error("use --book-name or --all-books")


if __name__ == "__main__":
    main()
