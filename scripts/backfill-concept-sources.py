#!/usr/bin/env python3
"""backfill-concept-sources.py — 概念页 sources 元数据机械回填（一次性维护工具）

背景（2026-12-04 评估）：330 概念页中 175 页 sources 为空/缺失，
sources-shrink 门禁与 query 置信度评估失去机器依据。

原理：source 页正文的出站 [[wikilink]] 即「该源支撑该概念」的证据，
反向聚合后可机械重建 sources 数组。只处理 sources 为空/缺失的页面，
非空列表一律不碰（可能是策展结果）。落盘复用 wiki-update.py add-source
（存在性校验 + 追加式写入 + 自动 touch updated）。

用法:
  python3 scripts/backfill-concept-sources.py --dry-run   # 预览映射，不写盘
  python3 scripts/backfill-concept-sources.py             # 执行回填
"""
import glob
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIKI = os.path.join(ROOT, "wiki")
DRY = "--dry-run" in sys.argv

LINK_RE = re.compile(r"\[\[([^\]|#]+)")


def stem_pages(d):
    out = {}
    for f in glob.glob(os.path.join(WIKI, d, "*.md")):
        name = os.path.splitext(os.path.basename(f))[0]
        if name != "index":
            out[name] = f
    return out


def fm_sources_empty(text):
    """sources 为空/缺失 → True（需回填）；非空 → False（跳过）"""
    fm = text.split("---", 2)
    if len(fm) < 3:
        return False  # 无 frontmatter，不动
    fmtext = fm[1]
    m = re.search(r"^sources:\s*(.*)$", fmtext, re.M)
    if not m:
        return True
    inline = m.group(1).strip()
    if inline and inline != "[]":
        return False
    # block list 形式: sources:\n  - x
    after = fmtext[m.end():]
    if re.match(r"^(?:\s*\n)?(?:[ \t]+- .+\n)+", after):
        return False
    return True


def main():
    concepts = stem_pages("concepts")
    entities = stem_pages("entities")  # wikilink 消歧用（同名冲突时报出）
    sources = stem_pages("sources")

    # 反推：source 页出站链接 → 概念
    support = {c: set() for c in concepts}
    for src_name, src_path in sources.items():
        body = open(src_path, encoding="utf-8", errors="ignore").read()
        # 跳过 frontmatter（permalink 等字段可能含方括号样式文本）
        parts = body.split("---", 2)
        bodytext = parts[2] if len(parts) >= 3 else body
        for m in LINK_RE.finditer(bodytext):
            target = m.group(1).strip().split("/")[-1].removesuffix(".md")
            if target in support:
                support[target].add(src_name)
            elif target in entities:
                pass  # 实体链接不管（本次只回填概念页）

    todo, empty_unfixable, skipped = [], [], []
    for c, path in sorted(concepts.items()):
        text = open(path, encoding="utf-8", errors="ignore").read()
        if not fm_sources_empty(text):
            skipped.append(c)
            continue
        srcs = sorted(support.get(c, ()))
        if srcs:
            todo.append((c, srcs))
        else:
            empty_unfixable.append(c)

    print(f"概念页总数: {len(concepts)}")
    print(f"sources 非空（跳过）: {len(skipped)}")
    print(f"待回填: {len(todo)}（共 {sum(len(s) for _, s in todo)} 条 source 引用）")
    print(f"零支撑证据、无法回填: {len(empty_unfixable)}")

    if DRY:
        for c, s in todo[:10]:
            print(f"  [dry] {c} <- {len(s)} 源: {', '.join(s[:3])}{' …' if len(s) > 3 else ''}")
        if len(todo) > 10:
            print(f"  … 及其余 {len(todo) - 10} 页")
        if empty_unfixable:
            print("  无法回填（源页零链接，疑命名漂移或孤儿，留人工）:")
            for c in empty_unfixable[:15]:
                print(f"    - {c}")
        return

    changed = 0
    for c, srcs in todo:
        r = subprocess.run(
            [sys.executable, os.path.join(ROOT, "scripts", "wiki-update.py"),
             "add-source", c, *srcs],
            capture_output=True, text=True, cwd=ROOT)
        if r.returncode == 0:
            changed += 1
        else:
            print(f"  FAIL {c}: {r.stderr.strip().splitlines()[-1] if r.stderr else r.stdout.strip()[:80]}")

    print(f"已回填: {changed}/{len(todo)} 页")
    print("验证: python3 scripts/wiki-lint.py --json 后看 单源概念/缺confidence 类警告变化")


if __name__ == "__main__":
    main()
