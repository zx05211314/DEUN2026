"""Run pipeline for all novels under novels/ directory, each outputs to output/{book}/."""

from __future__ import annotations

import sys


def main():
    msg = (
        "Deprecated: scripts/multi_book_pipeline.py bypasses staged outputs and manifest generation.\n"
        "Use `python -m scripts.run_pipeline` per book or the job runner (`scripts.job_runner`)."
    )
    print(msg, file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
