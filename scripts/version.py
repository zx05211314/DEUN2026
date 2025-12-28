from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional, Tuple


PIPELINE_VERSION = "0.9.0"


def _get_git_commit(root: Path) -> Optional[str]:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            rev = result.stdout.strip()
            if rev:
                return rev
    except Exception:
        pass
    return None


def get_pipeline_version(root: Path | None = None) -> Tuple[str, Optional[str]]:
    repo_root = root or Path(__file__).resolve().parents[1]
    git_commit = _get_git_commit(repo_root)
    if git_commit:
        return f"{PIPELINE_VERSION}+git.{git_commit}", git_commit
    return f"{PIPELINE_VERSION}+local", None
