"""CLI wrapper for running the pipeline with common flags."""

from __future__ import annotations

import sys


def main():
    msg = (
        "Deprecated: scripts/cli_runner.py is out of contract and may produce incompatible outputs.\n"
        "Use `python -m scripts.run_pipeline ...` or `python -m scripts.job_runner ...` instead."
    )
    print(msg, file=sys.stderr)
    raise SystemExit(2)


if __name__ == "__main__":
    main()
