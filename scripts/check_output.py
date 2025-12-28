"""Quick output completeness checker."""

import argparse
from pathlib import Path

from app.utils import fs, resolver


REQUIRED = [
    "items.json",
    "relations.json",
    "semantic_relations.json",
    "timeline.json",
]

OPTIONAL_WARN = ["speaker_summary.json"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--book-name", required=True, help="Book/output subdir name")
    args = parser.parse_args()

    book_root = resolver.book_dir(Path("output"), args.book_name)
    resolved = resolver.choose_run(book_root, prefer="default")
    if resolved.mode == "runs" and resolved.run_id:
        base = resolver.run_artifacts_dir(book_root, resolved.run_id)
    else:
        base = book_root
    missing = []
    warn = []
    for fname in REQUIRED:
        if not fs.exists(base / fname):
            missing.append(fname)
    for fname in OPTIONAL_WARN:
        if not fs.exists(base / fname):
            warn.append(fname)

    if missing:
        print(f"[ERROR] 缺少必要檔案：{', '.join(missing)} 於 {base}")
        exit(1)
    if warn:
        print(f"[WARN] 以下檔案未找到（可選）：{', '.join(warn)}")
    print(f"[OK] {args.book_name} 輸出檢查完成，必需檔案齊全。")
    exit(0)


if __name__ == "__main__":
    main()
