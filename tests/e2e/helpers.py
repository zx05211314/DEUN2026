from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.utils import resolver

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUTPUT_ROOT = ROOT / "output"
INPUT_ROOT = OUTPUT_ROOT / "_e2e_inputs"
PYTHON = sys.executable

DEFAULT_LOW_CONFIDENCE = float(os.getenv("E2E_LOW_CONFIDENCE_THRESHOLD", "0.5"))
DEFAULT_LIMIT = int(os.getenv("E2E_LIMIT", "50000"))
DEFAULT_SAMPLE_MODE = os.getenv("E2E_SAMPLE_MODE", "stride")
DEFAULT_SEED = int(os.getenv("E2E_SEED", "0"))
DEFAULT_MAX_BYTES = int(os.getenv("E2E_MAX_BYTES", "50"))


def env_path(var_name: str, default_rel: str) -> Path:
    value = os.getenv(var_name)
    if value:
        return Path(value)
    default_path = ROOT / default_rel
    if default_rel == "novels/book_small.txt" and not default_path.exists():
        fixture = ROOT / "tests" / "fixtures" / "book_small.txt"
        if fixture.exists():
            return fixture
        demo = ROOT / "novels" / "DEMO.txt"
        if demo.exists():
            return demo
    return default_path


def ensure_file(path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"{label} missing: {path}")


def ensure_input_copy(label: str, src: Path) -> Path:
    ensure_file(src, f"input({label})")
    INPUT_ROOT.mkdir(parents=True, exist_ok=True)
    dest = INPUT_ROOT / f"{label}.txt"
    try:
        if dest.exists():
            if dest.stat().st_size == src.stat().st_size and dest.stat().st_mtime >= src.stat().st_mtime:
                return dest
    except OSError:
        pass
    shutil.copy2(src, dest)
    return dest


def write_broken_input(label: str) -> Path:
    INPUT_ROOT.mkdir(parents=True, exist_ok=True)
    dest = INPUT_ROOT / f"{label}_broken.bin"
    dest.write_bytes(b"\xff\xfe\xfa\xfb")
    return dest


def run_cmd(args: List[str], *, expect_ok: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        args,
        cwd=ROOT,
        text=True,
        capture_output=True,
    )
    if expect_ok and proc.returncode != 0:
        raise AssertionError(
            f"command failed: {' '.join(args)}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    if not expect_ok and proc.returncode == 0:
        raise AssertionError(
            f"command unexpectedly succeeded: {' '.join(args)}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    return proc


def run_pipeline(
    *,
    book: str,
    novel_path: Path,
    extra_args: Optional[List[str]] = None,
    expect_ok: bool = True,
) -> subprocess.CompletedProcess:
    args = [
        PYTHON,
        "-m",
        "scripts.run_pipeline",
        "--book-name",
        book,
        "--novel-path",
        str(novel_path),
        "--low-confidence-threshold",
        str(DEFAULT_LOW_CONFIDENCE),
    ]
    if extra_args:
        args.extend(extra_args)
    return run_cmd(args, expect_ok=expect_ok)


def run_replay(
    *,
    book: str,
    run_id: str,
    allow_mismatch: bool = False,
    expect_ok: bool = True,
) -> subprocess.CompletedProcess:
    args = [
        PYTHON,
        "-m",
        "scripts.replay_run",
        "--book",
        book,
        "--run-id",
        run_id,
    ]
    if allow_mismatch:
        args.append("--allow-mismatch")
    return run_cmd(args, expect_ok=expect_ok)


def run_compare(
    *,
    book: str,
    run_a: str,
    run_b: str,
    limit: int = DEFAULT_LIMIT,
    sample_mode: str = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SEED,
    max_bytes: int = DEFAULT_MAX_BYTES,
    expect_ok: bool = True,
) -> subprocess.CompletedProcess:
    args = [
        PYTHON,
        "-m",
        "scripts.compare_runs",
        "--book",
        book,
        "--a",
        run_a,
        "--b",
        run_b,
        "--limit",
        str(limit),
        "--sample-mode",
        sample_mode,
        "--seed",
        str(seed),
        "--max-bytes",
        str(max_bytes),
    ]
    return run_cmd(args, expect_ok=expect_ok)


def run_quality(
    *,
    book: str,
    run_id: Optional[str] = None,
    all_runs: bool = False,
    limit: int = DEFAULT_LIMIT,
    sample_mode: str = DEFAULT_SAMPLE_MODE,
    seed: int = DEFAULT_SEED,
    max_bytes: int = DEFAULT_MAX_BYTES,
    expect_ok: bool = True,
) -> subprocess.CompletedProcess:
    args = [
        PYTHON,
        "-m",
        "scripts.quality_report",
        "--book",
        book,
        "--limit",
        str(limit),
        "--sample-mode",
        sample_mode,
        "--seed",
        str(seed),
        "--max-bytes",
        str(max_bytes),
    ]
    if all_runs:
        args.append("--all")
    elif run_id:
        args.extend(["--run-id", run_id])
    else:
        raise ValueError("run_id is required when all_runs=False")
    return run_cmd(args, expect_ok=expect_ok)


def parse_cache_hit(text: str) -> Optional[bool]:
    for line in text.splitlines():
        if line.startswith("cache_hit="):
            value = line.split("=", 1)[1].strip().lower()
            if value in {"true", "false"}:
                return value == "true"
    return None


def read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def metadata_path(book: str, run_id: Optional[str] = None) -> Path:
    book_dir = OUTPUT_ROOT / book
    if not run_id:
        run_id = resolver.get_default_run_id(book_dir)
    if not run_id:
        return resolver.metadata_summary_path(book_dir)
    return resolver.run_metadata_path(book_dir, str(run_id))


def load_metadata(book: str, run_id: Optional[str] = None) -> Dict[str, Any]:
    book_dir = OUTPUT_ROOT / book
    if not run_id:
        run_id = resolver.get_default_run_id(book_dir)
        if not run_id:
            return {}
    data = read_json(resolver.run_metadata_path(book_dir, str(run_id)), {})
    return data if isinstance(data, dict) else {}


def job_path(book: str, run_id: str) -> Path:
    return OUTPUT_ROOT / book / "_runs" / run_id / "job.json"


def load_job(book: str, run_id: str) -> Dict[str, Any]:
    data = read_json(job_path(book, run_id), {})
    return data if isinstance(data, dict) else {}


def _parse_iso(ts: Any) -> float:
    if not ts:
        return 0.0
    try:
        value = str(ts).replace("Z", "+00:00")
        return datetime.fromisoformat(value).timestamp()
    except Exception:
        return 0.0


def list_runs(book: str) -> List[Dict[str, Any]]:
    runs_dir = OUTPUT_ROOT / book / "_runs"
    results: List[Dict[str, Any]] = []
    if not runs_dir.exists():
        return results
    for run_dir in runs_dir.iterdir():
        if not run_dir.is_dir():
            continue
        job = read_json(run_dir / "job.json", {})
        if not isinstance(job, dict):
            job = {}
        run_id = str(job.get("run_id") or run_dir.name)
        results.append(
            {
                "run_id": run_id,
                "status": job.get("status") or "unknown",
                "started_at": job.get("started_at"),
                "ended_at": job.get("ended_at"),
                "_ts": _parse_iso(job.get("started_at")) or _parse_iso(job.get("ended_at")) or run_dir.stat().st_mtime,
            }
        )
    results.sort(key=lambda item: item.get("_ts", 0), reverse=True)
    return results


def completed_runs(book: str) -> List[str]:
    return [run["run_id"] for run in list_runs(book) if run.get("status") == "completed"]


def default_run_id(book: str) -> str:
    book_dir = OUTPUT_ROOT / book
    run_id = resolver.get_default_run_id(book_dir)
    if not run_id:
        summary = read_json(resolver.metadata_summary_path(book_dir), {})
        if isinstance(summary, dict):
            run_id = summary.get("default_run_id") or summary.get("latest_run_id")
    if not run_id:
        raise AssertionError(f"default_run_id missing for {book}")
    return str(run_id)


def ensure_completed_runs(
    *,
    book: str,
    novel_path: Path,
    count: int,
    extra_args: Optional[List[str]] = None,
) -> List[str]:
    force_new = os.getenv("E2E_FORCE_RUNS") == "1"
    if force_new:
        seen = set(completed_runs(book))
        fresh: List[str] = []
        while len(fresh) < count:
            run_pipeline(book=book, novel_path=novel_path, extra_args=extra_args, expect_ok=True)
            runs = completed_runs(book)
            for run_id in runs:
                if run_id not in seen and run_id not in fresh:
                    fresh.append(run_id)
            seen = set(runs)
        return fresh[:count]

    runs = completed_runs(book)
    while len(runs) < count:
        run_pipeline(book=book, novel_path=novel_path, extra_args=extra_args, expect_ok=True)
        runs = completed_runs(book)
    return runs[:count]


def normalize_error_type(value: Any) -> str:
    if value is None:
        return ""
    normalized = str(value).strip().upper()
    if normalized.endswith("_ERROR"):
        normalized = normalized[: -len("_ERROR")]
    return normalized


def large_input_available() -> bool:
    path = env_path("E2E_LARGE_PATH", "novels/book_large.txt")
    if path.exists():
        return True
    if os.getenv("E2E_REQUIRE_LARGE"):
        raise FileNotFoundError(f"large input missing: {path}")
    return False
