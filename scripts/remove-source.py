#!/usr/bin/env python3
"""remove-source.py — 确定性删除一个 raw 源及其源摘要页，并清理全 wiki 的机械引用。

灵感：index-add-source.py 的镜像操作（Mark Erikson devplans.ts 模式）。删除一个源时，
以下环节全是机械搬运、不应让 compiler/coordinator 手工做（曾有一单删除清理花 153K token）：
  1. 删除源页文件 wiki/sources/<slug>.md（可选：连带删除挂靠的 raw 文件）
  2. 从 index.md 的 Sources 表删除对应行，并用 wiki-status.status() 重算概要计数
  3. 全 wiki 页面 frontmatter 的 sources: 数组删除该 slug（保留其他源）
  4. 输出「正文引用行清单」（file:line: 内容）——供 compiler 只处理这些行的改指/摘除，
    不必通读全文

脚本只做确定性搬运，不碰正文语义（正文里 [[slug]] 改指到哪个姊妹源由 compiler 判断）。

用法：
  python3 scripts/remove-source.py <slug> [--raw raw路径...] [--dry-run]

示例：
  python3 scripts/remove-source.py 旧源slug --raw raw/旧源.md --raw raw/挂靠源.md

输出：
  每个动作的变更摘要 + 正文引用行清单（stdout）。若某页删后 sources 为空或剩 1 个，打印警告。
"""
from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
WIKI = BASE / "wiki"
SOURCES = WIKI / "sources"
INDEX = WIKI / "index.md"
# 这些目录/文件的机械引用不清理（health 是机器报告、index 单独处理、notes 外部写入保留）
SKIP_DIRS = {"health", ".changelog", "index-scopes"}
SKIP_FILES = {"index.md"}

COUNT_KEYS = {
    "总页面数": "total_pages",
    "源文件数": "sources",
    "概念页数": "concepts",
    "实体页数": "entities",
    "合成页数": "synthesis",
    "笔记页数": "notes",
}


def _load_status():
    path = BASE / "scripts" / "wiki-status.py"
    spec = importlib.util.spec_from_file_location("wiki_status", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


compute_status = _load_status().status


def split_frontmatter(text: str) -> tuple[str, str]:
    """拆 frontmatter 与正文；无 frontmatter 返回 ("", text)。"""
    if not text.startswith("---"):
        return "", text
    end = text.find("---", 3)
    if end == -1:
        return "", text
    return text[3:end], text[end + 3 :]


def remove_slug_from_sources(fm: str, slug: str) -> tuple[str, bool]:
    """从 frontmatter 的 sources: 数组删除 slug，保留原缩进风格。

    兼容两种写法：
      sources:
        - slug-a          (行首缩进 2)
      sources:
      - slug-a            (行首无缩进，非标准但本项目出现过)
      sources: [a, b]     (inline 数组)
    返回 (新 frontmatter, 是否发生了删除)。
    """
    if slug not in fm:
        return fm, False
    lines = fm.split("\n")
    changed = False
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = re.match(r"^(\s*)sources:(\s*)(.*)$", line)
        if not m:
            out.append(line)
            i += 1
            continue
        indent, sep, inline = m.group(1), m.group(2), m.group(3).strip()
        if inline.startswith("[") and inline.endswith("]"):  # inline 数组
            items = [v.strip().strip("\"'") for v in inline[1:-1].split(",")]
            if slug in items:
                items = [v for v in items if v != slug]
                changed = True
                new_inline = ", ".join(items)
                out.append(f"{indent}sources:{sep}[{new_inline}]")
            else:
                out.append(line)
            i += 1
            continue
        # 块状列表：收集 sources 后的所有列表项（以 - 开头且缩进 >= 该 key 的缩进）
        out.append(line)
        i += 1
        items_indent = None
        items_lines: list[str] = []
        while i < len(lines):
            bl = lines[i]
            m2 = re.match(r"^(\s*)-(\s*)(.*)$", bl)
            if not m2:
                break  # 非列表项：sources 块结束
            if items_indent is None:
                items_indent = len(m2.group(1))
            if len(m2.group(1)) < len(indent):
                break  # 缩进小于 key：不是本 key 的子项
            item = m2.group(3).strip().strip("\"'")
            if item == slug:
                changed = True
            else:
                items_lines.append(bl)
            i += 1
        out.extend(items_lines)
    return "\n".join(out), changed


def count_sources_items(fm: str) -> int:
    """统计 frontmatter 中 sources 数组的项数（块状 `- x` 或 inline `[a, b]`）。"""
    m = re.search(r"^sources:\s*\[([^\]]*)\]", fm, re.MULTILINE)
    if m:
        return len([x for x in m.group(1).split(",") if x.strip()])
    n = 0
    in_block = False
    for line in fm.split("\n"):
        s = line.strip()
        if s.startswith("sources:"):
            in_block = True
        elif in_block and s.startswith("- "):
            n += 1
        elif in_block and s and not s.startswith("#"):
            in_block = False  # 块结束（下一个 key）
    return n


def clean_frontmatter(rel: Path, slug: str, dry_run: bool) -> list[str]:
    """清理单个 wiki 页 frontmatter 的 sources 数组。返回变更摘要。"""
    text = rel.read_text(encoding="utf-8")
    fm, body = split_frontmatter(text)
    if not fm:
        return []
    new_fm, changed = remove_slug_from_sources(fm, slug)
    if not changed:
        return []
    # 统计删后剩几个 source
    remaining = count_sources_items(new_fm)
    warn = ""
    if remaining <= 1:
        warn = f"  ⚠️ 删后 sources 仅剩 {remaining} 个（可能是脆弱单源概念，需策展判断）"
    if not dry_run:
        rel.write_text(f"---{new_fm}---{body}", encoding="utf-8")
    return [f"frontmatter 清理 [{rel}] 删除 sources 项「{slug}」{warn}"]


def remove_index_row(slug: str, dry_run: bool) -> list[str]:
    """从 index.md Sources 表删除 `| [[slug]] |` 行并重算概要计数。"""
    text = INDEX.read_text(encoding="utf-8")
    changes = []

    # 只在 Sources 表区域内删（## Sources 到 ## Concepts 之间），避免误删其他表的同名行
    lines = text.splitlines()
    seg_start = next((i for i, l in enumerate(lines) if re.match(r"^##\s+Sources", l)), None)
    seg_end = next((i for i, l in enumerate(lines) if re.match(r"^##\s+Concepts", l)), len(lines))
    if seg_start is None:
        changes.append("Error: 找不到 Sources 表头（index 结构异常，跳过）")
    else:
        kept: list[str] = []
        removed = 0
        for i, l in enumerate(lines):
            is_in_seg = seg_start <= i < seg_end
            if is_in_seg and re.match(r"^\|\s*\[\[" + re.escape(slug) + r"(\||\]\])", l):
                removed += 1
            else:
                kept.append(l)
        if removed:
            changes.append(f"index Sources 表删除 {removed} 行 [[{slug}]]")
        lines = kept

    # 重算概要计数（删除源页后 total 减少）
    counts = compute_status()
    new_text = "\n".join(lines)
    for label, key in COUNT_KEYS.items():
        new_text = re.sub(rf"(?m)^- {label}：\d+$", f"- {label}：{counts[key]}", new_text)
    changes.append(f"概要计数同步（总 {counts['total_pages']} 页）")

    if not dry_run:
        INDEX.write_text(new_text, encoding="utf-8")
    return changes


def collect_body_refs(slug: str) -> list[str]:
    """遍历全 wiki（排除 health/index/被删源页），输出正文里引用该 slug 的行清单。

    只收集 frontmatter 之后的正文行；frontmatter sources 数组由 clean_frontmatter 处理过。
    """
    pat = re.compile(r"\[\[" + re.escape(slug) + r"(\||\]\])")
    hits: list[str] = []
    for p in WIKI.rglob("*.md"):
        rel = p.relative_to(WIKI)
        if rel.parts[0] in SKIP_DIRS or rel.name in SKIP_FILES:
            continue
        if rel == SOURCES.relative_to(WIKI) / f"{slug}.md":
            continue  # 被删源页本身
        text = p.read_text(encoding="utf-8")
        _, body = split_frontmatter(text)
        for no, line in enumerate(body.splitlines(), start=1):
            if pat.search(line):
                line = line.strip()
                hits.append(f"{p}::{no}: {line}")
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("slug", help="被删 source 页文件名 stem（不含 .md）")
    parser.add_argument("--raw", action="append", default=[], help="连带删除的 raw 文件（相对 BASE，可重复）")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    changes: list[str] = []
    dry = args.dry_run

    # 1. 删除源页
    sp = SOURCES / f"{args.slug}.md"
    if sp.exists():
        changes.append(f"删除源页 {sp.relative_to(BASE)}")
        if not dry:
            sp.unlink()
    else:
        changes.append(f"Warning: 源页不存在 {sp.relative_to(BASE)}（跳过）")

    # 2. 删除 raw 文件
    for rp in args.raw:
        p = BASE / rp
        if p.exists():
            changes.append(f"删除 raw {rp}")
            if not dry:
                p.unlink()
        else:
            changes.append(f"Warning: raw 不存在 {rp}（跳过）")

    # 3. 全 wiki frontmatter 清理
    for p in WIKI.rglob("*.md"):
        rel = p.relative_to(WIKI)
        if rel.parts[0] in SKIP_DIRS or rel.name in SKIP_FILES:
            continue
        if rel == SOURCES.relative_to(WIKI) / f"{args.slug}.md":
            continue
        changes.extend(clean_frontmatter(p, args.slug, dry))

    # 4. index Sources 行删除 + 计数
    changes.extend(remove_index_row(args.slug, dry))

    # 5. 正文引用行清单
    hits = collect_body_refs(args.slug)
    if not dry:
        # 幂等：删除后不应再有任何引用
        hits = collect_body_refs(args.slug)

    print("\n".join(changes))
    print("\n== 正文引用行清单（需 compiler 判断改指/摘除，共 %d 处）==" % len(hits))
    for h in hits:
        print(h)
    if hits:
        print("\n提示：改指目标可用 `python3 scripts/wiki-relink.py suggest <page>` 生成候选，agent 只确认。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
