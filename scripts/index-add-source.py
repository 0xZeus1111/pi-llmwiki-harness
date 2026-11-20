#!/usr/bin/env python3
"""index-add-source.py — 确定性把 source 页注册进 index.md 的 Sources 表并同步概要计数。

灵感：Mark Erikson 的 devplans.ts 确定性脚本——凡能由文件推导的信息，不让 LLM 手工搬运。

从 source 页 frontmatter（source_files / compiled / tags）与「一句话结论」首句推导表格行，
插入 Sources 表顶部（日期倒序）；再用 scripts/wiki-status.py 的 status() 重算概要计数
（总页面数/源文件数/概念/实体/合成/笔记 + 最后更新），彻底消灭 index 计数漂移。

用法：
  python3 scripts/index-add-source.py <source-slug> [--dry-run]

幂等：对应行已存在则跳过插入（仍会同步计数）。
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from datetime import date
from pathlib import Path


def _load_status():
    """加载同目录 wiki-status.py（文件名含连字符，无法直接 import）。"""
    path = Path(__file__).resolve().parent / "wiki-status.py"
    spec = importlib.util.spec_from_file_location("wiki_status", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


compute_status = _load_status().status

BASE = Path(__file__).resolve().parent.parent
WIKI = BASE / "wiki"
SOURCES = WIKI / "sources"
INDEX = WIKI / "index.md"

COUNT_KEYS = {
    "总页面数": "total_pages",
    "源文件数": "sources",
    "概念页数": "concepts",
    "实体页数": "entities",
    "合成页数": "synthesis",
    "笔记页数": "notes",
}


def parse_frontmatter(text: str) -> dict:
    """解析 YAML-like frontmatter（兼容缩进与无缩进列表两种风格）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("---", 3)
    if end == -1:
        return {}
    lines = text[3:end].strip().split("\n")
    meta: dict = {}
    current_key = None
    current_list: list[str] = []
    for line in lines:
        if line.startswith("  - ") or line.startswith("- "):
            if current_key:
                item = line[4:] if line.startswith("  - ") else line[2:]
                current_list.append(item.strip())
        else:
            if current_key and current_list:
                meta[current_key] = current_list
                current_list = []
            if ":" in line:
                key, _, val = line.partition(":")
                current_key = key.strip()
                val = val.strip()
                if val.startswith("[") and val.endswith("]"):
                    meta[current_key] = [v.strip().strip("\"'") for v in val[1:-1].split(",")]
                    current_key = None
                elif val:
                    meta[current_key] = val.strip("\"'")
                    current_key = None
                else:
                    current_list = []
    if current_key and current_list:
        meta[current_key] = current_list
    return meta


def one_line_conclusion(body: str) -> str:
    """取「一句话结论」节的第一段正文，去掉（来源：…）尾缀。"""
    m = re.search(r"^##\s+一句话结论\s*$", body, re.MULTILINE)
    if not m:
        return ""
    rest = body[m.end():]
    # 到下一个 ## 节为止
    next_section = re.search(r"^##\s+", rest, re.MULTILINE)
    if next_section:
        rest = rest[: next_section.start()]
    line = ""
    for ln in rest.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            line = ln
            break
    line = re.sub(r"（来源：.*?）$", "", line).strip()
    line = re.sub(r"[。\s]+$", "", line)
    return line


def build_row(slug: str) -> str | None:
    """由 source 页推导 Sources 表行；缺关键字段返回 None。"""
    page = SOURCES / f"{slug}.md"
    if not page.exists():
        print(f"Error: source page not found: {page}", file=sys.stderr)
        return None
    text = page.read_text(encoding="utf-8")
    meta = parse_frontmatter(text)

    raw_files = meta.get("source_files", [])
    if isinstance(raw_files, str):
        raw_files = [raw_files]
    if not raw_files:
        print(f"Error: source page lacks source_files: {slug}", file=sys.stderr)
        return None
    raw = raw_files[0]

    tags = meta.get("tags", [])
    if isinstance(tags, str):
        tags = [tags]
    tags_str = ", ".join(tags)

    compiled = meta.get("compiled", "")
    if not compiled:
        print(f"Error: source page lacks compiled date: {slug}", file=sys.stderr)
        return None

    body = text[text.find("---", 3) + 3:] if text.startswith("---") else text
    conclusion = one_line_conclusion(body)
    if not conclusion:
        print(f"Warning: source page has no 一句话结论: {slug}", file=sys.stderr)
        conclusion = "（未写一句话结论）"

    return f"| [[{slug}]] | {raw} | {conclusion} | {compiled} | {tags_str} |"


def insert_row(text: str, row: str) -> str | None:
    """把行插入「Sources」表头分隔行之后。找不到表头返回 None。"""
    lines = text.splitlines()
    idx = next(
        (i for i, l in enumerate(lines) if re.match(r"^##\s+Sources", l)),
        None,
    )
    if idx is None:
        return None
    tbl = next(
        (i for i in range(idx + 1, len(lines)) if lines[i].lstrip().startswith("|")),
        None,
    )
    if tbl is None:
        return None
    sep = tbl + 1  # 分隔行 |------|
    lines.insert(sep + 1, row)
    return "\n".join(lines)


def insert_row_after_section(text: str, row: str, section: str) -> str | None:
    """把行插入指定「## section」表头分隔行之后。找不到表头返回 None。"""
    lines = text.splitlines()
    idx = next(
        (i for i, l in enumerate(lines) if re.match(rf"^##\s+{re.escape(section)}", l)),
        None,
    )
    if idx is None:
        return None
    tbl = next(
        (i for i in range(idx + 1, len(lines)) if lines[i].lstrip().startswith("|")),
        None,
    )
    if tbl is None:
        return None
    lines.insert(tbl + 2, row)
    return "\n".join(lines)


def sync_counts(text: str, today: str) -> str:
    """用 wiki-status.status() 重算概要计数并刷新最后更新。"""
    counts = compute_status()
    for label, key in COUNT_KEYS.items():
        text = re.sub(rf"(?m)^- {label}：\d+$", f"- {label}：{counts[key]}", text)
    text = re.sub(r"(?m)^- 最后更新：\d{4}-\d{2}-\d{2}$", f"- 最后更新：{today}", text)
    return text


def add_source_row(slug: str, index_path: Path = INDEX, dry_run: bool = False) -> str:
    """注册 source 页到 index（行插入 + 计数同步）。返回变更摘要。"""
    row = build_row(slug)
    if row is None:
        raise SystemExit(1)

    text = index_path.read_text(encoding="utf-8")
    changes = []
    if f"| [[{slug}]] |" in text:
        changes.append(f"row [[{slug}]] 已存在，跳过插入")
    else:
        new_text = insert_row(text, row)
        if new_text is None:
            print(f"Error: 找不到 Sources 表头 in {index_path}", file=sys.stderr)
            raise SystemExit(1)
        text = new_text
        changes.append(f"插入行 {row}")

    today = date.today().isoformat()
    text = sync_counts(text, today)
    changes.append(f"概要计数同步（总 {compute_status()['total_pages']} 页）+ 最后更新 {today}")

    if not dry_run:
        index_path.write_text(text, encoding="utf-8")
    return "\n".join(changes)


def add_table_row(section: str, slug: str, row: str,
                  index_path: Path = INDEX, dry_run: bool = False) -> str:
    """往 index 的指定表（Concepts/Entities/…）插一行 + 同步计数。幂等。"""
    text = index_path.read_text(encoding="utf-8")
    changes = []
    if f"| [[{slug}]] |" in text:
        changes.append(f"row [[{slug}]] 已存在，跳过插入")
    else:
        new_text = insert_row_after_section(text, row, section)
        if new_text is None:
            print(f"Error: 找不到 {section} 表头 in {index_path}", file=sys.stderr)
            raise SystemExit(1)
        text = new_text
        changes.append(f"[{section}] 插入行 {row}")
    today = date.today().isoformat()
    text = sync_counts(text, today)
    changes.append(f"概要计数同步（总 {compute_status()['total_pages']} 页）")
    if not dry_run:
        index_path.write_text(text, encoding="utf-8")
    return "\n".join(changes)


def add_concept_row(slug: str, summary: str, confidence: str = "low",
                    source_count: int = 1, index_path: Path = INDEX,
                    dry_run: bool = False) -> str:
    """注册概念页到 index Concepts 表。"""
    return add_table_row(
        "Concepts", slug, f"| [[{slug}]] | {summary} | {confidence} | {source_count} |",
        index_path, dry_run,
    )


def add_entity_row(slug: str, etype: str, summary: str,
                   index_path: Path = INDEX, dry_run: bool = False) -> str:
    """注册实体页到 index Entities 表。"""
    return add_table_row(
        "Entities", slug, f"| [[{slug}]] | {etype} | {summary} |",
        index_path, dry_run,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("slug", help="source 页文件名 stem（不含 .md）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    print(add_source_row(args.slug, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
