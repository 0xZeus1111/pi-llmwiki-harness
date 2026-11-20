#!/usr/bin/env python3
"""log-append.py — 确定性追加 log.md 条目（agent 永不 Read 它要更新的文件）。

灵感：Mark Erikson 的 devplans.ts "progress 占位临时文件 + 脚本确定性 append" 模式。
coordinator 只提供参数，脚本负责带时间戳追加，杜绝手工 Edit 破坏既有条目
（曾发生手工 Edit 吞掉相邻条目标题行的真实事故）。

用法：
  python3 scripts/log-append.py <operation> <theme> --desc "一句话描述" [--pages "[[a]], [[b]]"]
  python3 scripts/log-append.py <operation> <theme> --desc-file <file> [--pages-file <file>] [--when "YYYY-MM-DD HH:MM"]

operation 常用值：ingest / query / lint / batch / update；query→synthesis 用 "query → synthesis"。
描述或涉及页面较长/含特殊字符时，优先用 --desc-file / --pages-file。
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
LOG = BASE / "log.md"


def append_entry(
    operation: str,
    theme: str,
    desc: str,
    pages: str = "",
    when: str | None = None,
    log_path: Path = LOG,
    dry_run: bool = False,
) -> str:
    """向 log.md 追加一条条目，返回追加的标题行。dry_run 只计算不写入。"""
    ts = when or datetime.now().strftime("%Y-%m-%d %H:%M")
    log_path = Path(log_path)
    body = [f"## [{ts}] {operation} | {theme}", f"- 操作：{operation}", f"- 描述：{desc}"]
    if pages:
        body.append(f"- 涉及页面：{pages}")
    entry = "\n".join(body) + "\n"

    if not dry_run:
        text = log_path.read_text(encoding="utf-8").rstrip()
        # 保证条目之间隔一个空行
        text += "\n\n" + entry
        log_path.write_text(text, encoding="utf-8")
    return body[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("operation")
    parser.add_argument("theme")
    parser.add_argument("--desc")
    parser.add_argument("--desc-file", type=Path)
    parser.add_argument("--pages")
    parser.add_argument("--pages-file", type=Path)
    parser.add_argument("--when")
    args = parser.parse_args()

    if not args.desc and not args.desc_file:
        parser.error("需要 --desc 或 --desc-file")
    desc = args.desc
    if args.desc_file:
        if not args.desc_file.exists():
            parser.error(f"desc-file 不存在：{args.desc_file}")
        desc = args.desc_file.read_text(encoding="utf-8").strip()

    pages = args.pages
    if args.pages_file:
        if not args.pages_file.exists():
            parser.error(f"pages-file 不存在：{args.pages_file}")
        pages = args.pages_file.read_text(encoding="utf-8").strip()

    header = append_entry(args.operation, args.theme, desc, pages, args.when)
    print(f"Appended: {header}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
