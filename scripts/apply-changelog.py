#!/usr/bin/env python3
"""apply-changelog.py — 消费 compiler 产出的 changelog JSON，确定性更新 index + log。

灵感：Mark Erikson 的 subtask-handoffs「读后即归档」——compiler 只写一个 JSON 到
wiki/.changelog/，coordinator 跑本脚本完成 index 行 + log 条目的确定性搬运，再把
已处理文件归档到 wiki/.changelog/processed/（不污染共享结构）。

changelog JSON 契约（compiler 每次 ingest 末尾产出）：
{
  "operation": "ingest",                  // ingest / query / lint / batch / update / "query → synthesis"
  "theme": "编译 Mark Erikson 系列两篇",    // log 条目主题
  "description": "……",                     // log 条目描述（一句话）
  "when": "2026-10-09 15:31",              // 可选，默认取 apply 时刻
  "added_sources": ["slug1", "slug2"],     // 新增 source 页 → index Sources 行 + 计数
  "added_concepts": [                      // 新增概念页 → index Concepts 行（可选）
    {"slug": "内网穿透", "summary": "一句话", "confidence": "low", "source_count": 1}
  ],
  "added_entities": [                      // 新增实体页 → index Entities 行（可选）
    {"slug": "ssh", "type": "tool", "summary": "一句话"}
  ],
  "modified_pages": ["concept-a", "entity-b"]  // 涉及的其他页面 → log 涉及页面
}

用法：
  python3 scripts/apply-changelog.py wiki/.changelog/<file>.json
  python3 scripts/apply-changelog.py --all    # 处理 wiki/.changelog/ 下全部待处理 JSON

脚本只做确定性搬运；策展判断（是否值得建页、一句话结论措辞）仍在 coordinator。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CHANGELOG_DIR = BASE / "wiki" / ".changelog"
PROCESSED_DIR = CHANGELOG_DIR / "processed"
REQUIRED = {"operation", "theme", "description", "added_sources"}


def load_sibling(name: str):
    """按文件路径加载同目录脚本（文件名含连字符，无法直接 import）。"""
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LOG_APPEND = load_sibling("log-append")
INDEX_ADD_SOURCE = load_sibling("index-add-source")


def load_changelog(path: Path) -> dict:
    if not path.exists():
        print(f"Error: changelog not found: {path}", file=sys.stderr)
        raise SystemExit(1)
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    missing = REQUIRED - set(data)
    if missing:
        print(f"Error: {path.name} 缺字段 {sorted(missing)}", file=sys.stderr)
        raise SystemExit(1)
    return data


def apply_one(path: Path, dry_run: bool = False) -> str:
    data = load_changelog(path)
    added_sources = data.get("added_sources", [])
    modified = data.get("modified_pages", [])
    lines = []

    # 1) 新增 source 页 → index 行 + 计数同步
    for slug in added_sources:
        try:
            summary = INDEX_ADD_SOURCE.add_source_row(slug, dry_run=dry_run)
        except SystemExit:
            print(f"Error: add_source_row 失败，中止该 changelog：{path.name}", file=sys.stderr)
            return "\n".join(lines)
        lines.append(f"[index] {summary.splitlines()[0]}")

    # 1b) 新增概念/实体页 → index Concepts/Entities 行（可选）
    for c in data.get("added_concepts", []):
        summary = INDEX_ADD_SOURCE.add_concept_row(
            c["slug"], c.get("summary", ""), c.get("confidence", "low"),
            c.get("source_count", 1), dry_run=dry_run,
        )
        lines.append(f"[index] {summary.splitlines()[0]}")
    for e in data.get("added_entities", []):
        summary = INDEX_ADD_SOURCE.add_entity_row(
            e["slug"], e.get("type", ""), e.get("summary", ""), dry_run=dry_run,
        )
        lines.append(f"[index] {summary.splitlines()[0]}")

    # 2) log 条目
    pages = ", ".join(f"[[{s}]]" for s in added_sources + modified)
    when = data.get("when")
    header = LOG_APPEND.append_entry(
        data["operation"], data["theme"], data["description"], pages, when=when,
        dry_run=dry_run,
    )
    lines.append(f"[log] {header}")

    # 3) 归档（dry-run 不归档）
    if not dry_run:
        PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
        dest = PROCESSED_DIR / path.name
        path.replace(dest)
        lines.append(f"[archive] → {dest.relative_to(BASE)}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", nargs="?", type=Path, help="changelog JSON 文件路径")
    parser.add_argument("--all", action="store_true", help="处理 wiki/.changelog/ 下全部 *.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.all:
        if not CHANGELOG_DIR.exists():
            print(f"Error: {CHANGELOG_DIR} 不存在", file=sys.stderr)
            return 1
        files = sorted(CHANGELOG_DIR.glob("*.json"))
        if not files:
            print("没有待处理的 changelog JSON")
            return 0
        for f in files:
            print(f"=== {f.name} ===")
            print(apply_one(f, dry_run=args.dry_run))
        return 0

    if not args.path:
        parser.error("需要 <path> 或 --all")
    print(apply_one(args.path, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
