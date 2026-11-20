#!/usr/bin/env python3
"""检测源页「连接」节中过时的「（新建概念页）」标注。

compiler 编译时若目标概念页尚未建，会在连接节写「（新建概念页）/（新建实体页）/（新建）」；
若目标页随后已存在（同批并行已建或后续批次已建），标注即过时残留。本脚本列出待清理项，
--fix 时自动安全移除。

用法：
  python3 scripts/check-stale-annotations.py [--fix] [--json]
退出码：0 = 无过时标注；1 = 有过时标注（未 fix 时提示）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = ROOT / "wiki" / "sources"
CONCEPTS_DIR = ROOT / "wiki" / "concepts"
ENTITIES_DIR = ROOT / "wiki" / "entities"

# 连接节典型的过时标注写法 → 修复后的写法
FIX_RULES = [
    (r"（新建实体页）", ""),
    (r"（新建概念页）", ""),
    (r"（新建）", ""),
    (r"本讲新建概念页（", "本讲专讲（"),
    (r"本讲专讲概念页（新建）", "本讲专讲"),
    (r"本讲新建实体页（", "本讲专讲（"),
    (r"本讲专讲实体页（新建）", "本讲专讲"),
    (r"本讲新建概念页", "本讲专讲"),
]

STALE_RE = re.compile(
    r"（新建）|（新建概念页）|（新建实体页）|本讲新建概念页|本讲新建实体页|本讲专讲概念页（新建）|本讲专讲实体页（新建）"
)


def target_exists(target: str) -> bool:
    slug = target.split("|")[0].strip()
    return (CONCEPTS_DIR / f"{slug}.md").is_file() or (ENTITIES_DIR / f"{slug}.md").is_file()


def scan() -> list[dict[str, str]]:
    stale: list[dict[str, str]] = []
    for page in sorted(SOURCES_DIR.glob("*.md")):
        text = page.read_text(encoding="utf-8", errors="ignore")
        for line_no, line in enumerate(text.split("\n"), 1):
            if "新建" not in line:
                continue
            m = STALE_RE.search(line)
            if not m:
                continue
            target_m = re.search(r"\[\[([^\]|]+)", line)
            target = target_m.group(1).strip() if target_m else "?"
            if target_exists(target):
                stale.append({
                    "page": page.name,
                    "line": str(line_no),
                    "target": target,
                    "text": line.strip()[:120],
                })
    return stale


def fix(items: list[dict[str, str]]) -> int:
    from collections import defaultdict
    by_page: dict[str, list[int]] = defaultdict(list)
    for it in items:
        by_page[it["page"]].append(int(it["line"]))
    fixed = 0
    for page_name, line_nos in by_page.items():
        path = SOURCES_DIR / page_name
        text = path.read_text(encoding="utf-8", errors="ignore")
        lines = text.split("\n")
        for ln in sorted(set(line_nos)):
            idx = ln - 1
            if idx >= len(lines):
                continue
            for pat, rep in FIX_RULES:
                new = re.sub(pat, rep, lines[idx])
                if new != lines[idx]:
                    lines[idx] = new
                    fixed += 1
                    break
        path.write_text("\n".join(lines), encoding="utf-8")
    return fixed


def main() -> int:
    ap = argparse.ArgumentParser(description="Detect/fix stale 「（新建概念页）」 annotations in source pages.")
    ap.add_argument("--fix", action="store_true", help="automatically remove stale annotations")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    items = scan()
    if args.fix and items:
        fixed = fix(items)
        print(f"fix: 移除 {fixed} 处过时标注")
        # 修复后重新扫描，验证清零
        remain = scan()
        items = remain

    if args.json:
        print(json.dumps({"stale_annotations": items, "count": len(items)}, ensure_ascii=False, indent=2))
    else:
        if items:
            print(f"发现 {len(items)} 处过时「（新建）」标注（目标页均已存在）：")
            for it in items:
                print(f"  {it['page']}:{it['line']}  [[{it['target']}]]  {it['text']}")
            print("提示: 用 --fix 自动移除，或手动清理。")
            return 1
        print("无过时「（新建）」标注残留。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
