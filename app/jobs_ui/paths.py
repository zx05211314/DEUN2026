from __future__ import annotations

from pathlib import Path

from app.utils import resolver


def output_dir(output_root: str | Path, book_name: str) -> Path:
    return resolver.book_dir(Path(output_root), book_name)


def artifacts_dir(output_root: str | Path, book_name: str, run_id: str | None = None) -> Path:
    book_root = output_dir(output_root, book_name)
    if run_id:
        return resolver.run_artifacts_dir(book_root, run_id)
    chosen = resolver.choose_run(book_root, prefer="default")
    if chosen.mode == "runs" and chosen.selected:
        return resolver.run_artifacts_dir(book_root, chosen.selected.run_id)
    return book_root


def runs_dir(output_root: str | Path, book_name: str) -> Path:
    return resolver.runs_dir(output_dir(output_root, book_name))


def run_manifest_path(output_root: str | Path, book_name: str, run_id: str) -> Path:
    return resolver.run_manifest_path(output_dir(output_root, book_name), run_id)


def manifest_path(output_root: str | Path, book_name: str) -> Path:
    return output_dir(output_root, book_name) / "manifest.json"


def log_path(output_root: str | Path, book_name: str, job_id: int | str) -> Path:
    return output_dir(output_root, book_name) / ".work" / "logs" / f"job_{job_id}.log"
