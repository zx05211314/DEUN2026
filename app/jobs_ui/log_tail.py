from __future__ import annotations

import os
from pathlib import Path
from typing import List

from app.utils import fs


DEFAULT_TAIL_BYTES = 256 * 1024


def read_tail_lines(path: Path, max_lines: int, tail_bytes: int | None = None) -> List[str]:
    if not fs.exists(path):
        return []

    tail_bytes = tail_bytes or DEFAULT_TAIL_BYTES
    size = path.stat().st_size
    read_size = min(size, max(1, tail_bytes))

    with path.open("rb") as handle:
        if read_size < size:
            handle.seek(-read_size, os.SEEK_END)
        data = handle.read(read_size)

    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:]
    return lines
