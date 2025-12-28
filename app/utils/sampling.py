from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any, Iterable, Literal, Tuple

from app.utils import fs
SampleMode = Literal["head", "stride", "reservoir"]

DEFAULT_SAMPLE_LIMIT = 50000
DEFAULT_SAMPLE_MODE: SampleMode = "stride"
DEFAULT_SAMPLE_SEED = 0
DEFAULT_MAX_BYTES_MB = 50


def _load_json(path: Path, default: Any) -> Any:
    if not fs.exists(path):
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _iter_json_array(path: Path) -> Iterable[Any]:
    decoder = json.JSONDecoder()
    with path.open("r", encoding="utf-8") as handle:
        buffer = ""
        pos = 0
        in_array = False
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            buffer += chunk
            while True:
                if not in_array:
                    while pos < len(buffer) and buffer[pos].isspace():
                        pos += 1
                    if pos < len(buffer) and buffer[pos] == "[":
                        pos += 1
                        in_array = True
                    else:
                        break
                while pos < len(buffer) and buffer[pos].isspace():
                    pos += 1
                if pos < len(buffer) and buffer[pos] == "]":
                    return
                if pos < len(buffer) and buffer[pos] == ",":
                    pos += 1
                    continue
                if pos >= len(buffer):
                    break
                try:
                    item, next_pos = decoder.raw_decode(buffer, pos)
                except json.JSONDecodeError:
                    break
                pos = next_pos
                yield item
            if pos > 0:
                buffer = buffer[pos:]
                pos = 0


def _sample_list(records: list[Any], limit: int, mode: SampleMode, seed: int) -> list[Any]:
    total = len(records)
    if limit <= 0:
        return []
    if total <= limit:
        return list(records)
    if mode == "head":
        return records[:limit]
    if mode == "stride":
        step = max(1, math.ceil(total / limit))
        return records[::step][:limit]
    rng = random.Random(seed)
    sample: list[Any] = []
    for idx, item in enumerate(records):
        if idx < limit:
            sample.append(item)
        else:
            j = rng.randint(0, idx)
            if j < limit:
                sample[j] = item
    return sample


def _stream_head(path: Path, limit: int) -> Tuple[list[Any], int]:
    sample: list[Any] = []
    total = 0
    for item in _iter_json_array(path):
        total += 1
        if limit > 0 and len(sample) < limit:
            sample.append(item)
    return sample, total


def _stream_reservoir(path: Path, limit: int, seed: int) -> Tuple[list[Any], int]:
    rng = random.Random(seed)
    sample: list[Any] = []
    total = 0
    for item in _iter_json_array(path):
        total += 1
        if limit <= 0:
            continue
        if len(sample) < limit:
            sample.append(item)
        else:
            j = rng.randint(0, total - 1)
            if j < limit:
                sample[j] = item
    return sample, total


def _stream_count(path: Path) -> int:
    total = 0
    for _ in _iter_json_array(path):
        total += 1
    return total


def _stream_stride(path: Path, limit: int) -> Tuple[list[Any], int]:
    total = _stream_count(path)
    if limit <= 0 or total <= 0:
        return [], total
    step = max(1, math.ceil(total / limit))
    sample: list[Any] = []
    for idx, item in enumerate(_iter_json_array(path)):
        if idx % step == 0:
            sample.append(item)
            if len(sample) >= limit:
                break
    return sample, total


def sample_json_array(
    path: Path,
    *,
    limit: int = DEFAULT_SAMPLE_LIMIT,
    mode: SampleMode = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SAMPLE_SEED,
    max_bytes_mb: int | None = DEFAULT_MAX_BYTES_MB,
) -> tuple[list[Any], dict]:
    info = {
        "total_seen": 0,
        "sampled_n": 0,
        "sampled": False,
        "forced_by_size": False,
    }
    if not fs.exists(path):
        return [], info
    max_bytes = None if max_bytes_mb is None else max_bytes_mb * 1024 * 1024
    try:
        size_bytes = path.stat().st_size
    except Exception:
        size_bytes = 0
    if max_bytes is not None and size_bytes > max_bytes:
        info["forced_by_size"] = True
        if mode == "head":
            sample, total = _stream_head(path, limit)
        elif mode == "reservoir":
            sample, total = _stream_reservoir(path, limit, seed)
        else:
            sample, total = _stream_stride(path, limit)
        info["total_seen"] = total
        info["sampled_n"] = len(sample)
        info["sampled"] = len(sample) < total
        return sample, info

    data = _load_json(path, None)
    if not isinstance(data, list):
        return [], info
    total = len(data)
    sample = _sample_list(data, limit, mode, seed)
    info["total_seen"] = total
    info["sampled_n"] = len(sample)
    info["sampled"] = len(sample) < total
    return sample, info
