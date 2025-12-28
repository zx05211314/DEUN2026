from __future__ import annotations

from pathlib import Path
from typing import List, Optional


def exists(path: Path) -> bool:
    try:
        return path.exists()
    except Exception:
        return False


def is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except Exception:
        return False


def is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except Exception:
        return False


def iterdir(path: Path) -> List[Path]:
    try:
        return list(path.iterdir())
    except Exception:
        return []


def stat(path: Path) -> Optional[object]:
    try:
        return path.stat()
    except Exception:
        return None
