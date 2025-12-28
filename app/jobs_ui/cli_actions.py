from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

from app.utils.pipeline_flags import SKIP_FLAG_MAP
from app.utils.run_ids import sanitize_run_id

def _tail_text(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if max_lines > 0 and len(lines) > max_lines:
        lines = lines[-max_lines:]
    return "\n".join(lines)


def _run_command(args: List[str], cwd: Path | None = None, timeout_sec: int = 120) -> Dict[str, str | int]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    cmd_str = subprocess.list2cmdline(args)

    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout_sec,
            cwd=str(cwd) if cwd else None,
            env=env,
        )
        return {
            "command": cmd_str,
            "exit_code": proc.returncode,
            "stdout": _tail_text(proc.stdout or "", 200),
            "stderr": _tail_text(proc.stderr or "", 200),
        }
    except subprocess.TimeoutExpired:
        return {
            "command": cmd_str,
            "exit_code": 124,
            "stdout": "",
            "stderr": f"Command timed out after {timeout_sec}s",
        }


def _spawn_detached(args: List[str], cwd: Path | None = None) -> Dict[str, str | int]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    cmd_str = subprocess.list2cmdline(args)
    creationflags = 0
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP
    if hasattr(subprocess, "DETACHED_PROCESS"):
        creationflags |= subprocess.DETACHED_PROCESS
    try:
        proc = subprocess.Popen(
            args,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=True,
        )
        return {"command": cmd_str, "exit_code": 0, "pid": proc.pid}
    except Exception as exc:
        return {"command": cmd_str, "exit_code": 1, "stderr": str(exc), "pid": -1}


def cancel_job(job_id: int) -> Dict[str, str | int]:
    args = [sys.executable, "-m", "scripts.job_runner", "cancel", str(job_id)]
    return _run_command(args)


def validate_output(output_dir: Path) -> Dict[str, str | int]:
    args = [sys.executable, "-m", "scripts.validate_output_dir", str(output_dir)]
    return _run_command(args)


def enqueue_job(
    *,
    book_name: str,
    novel_path: Path,
    run_id: str | None = None,
    limit_chapters: int | None = None,
    limit_sentences: int | None = None,
    flags: Dict[str, Any] | None = None,
    timeout_sec: int | None = None,
    max_attempts: int | None = None,
    resume: bool = False,
    no_cache: bool = False,
) -> Dict[str, str | int]:
    args = [
        sys.executable,
        "-m",
        "scripts.job_runner",
        "enqueue",
        "--book-name",
        book_name,
        "--novel-path",
        str(novel_path),
    ]
    if run_id:
        safe_run_id = sanitize_run_id(run_id)
        if safe_run_id:
            args.extend(["--run-id", str(safe_run_id)])
    if limit_chapters is not None:
        args.extend(["--limit-chapters", str(limit_chapters)])
    if limit_sentences is not None:
        args.extend(["--limit-sentences", str(limit_sentences)])
    if timeout_sec is not None:
        args.extend(["--timeout-sec", str(timeout_sec)])
    if max_attempts is not None:
        args.extend(["--max-attempts", str(max_attempts)])
    if resume:
        args.append("--resume")
    if no_cache:
        args.append("--no-cache")

    flags = flags or {}
    for key, flag in SKIP_FLAG_MAP.items():
        if flags.get(key):
            args.append(flag)
    if flags.get("validate_strict"):
        args.append("--validate-strict")
    if flags.get("prompt_version"):
        args.extend(["--prompt-version", str(flags.get("prompt_version"))])
    if flags.get("low_confidence_threshold") is not None:
        args.extend(["--low-confidence-threshold", str(flags.get("low_confidence_threshold"))])

    return _run_command(args)


def start_worker_once(*, max_workers: int = 1) -> Dict[str, str | int]:
    args = [
        sys.executable,
        "-m",
        "scripts.job_runner",
        "worker",
        "--once",
        "--max-workers",
        str(max_workers),
    ]
    return _spawn_detached(args)
