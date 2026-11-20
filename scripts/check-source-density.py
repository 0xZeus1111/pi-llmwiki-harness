#!/usr/bin/env python3
"""Compile-density check: 判断源页是「真编译」还是「论证链搬运」的机械信号。

给 compiler 做自检、给 qa 做预筛、给 coordinator 做一键验收。三个信号：

  1. line_ratio    — 源页行数 / raw 行数。>=1 时散文必然未压缩（CLAUDE.md 硬判据，须返工）。
  2. fence_parity  — ``` fence 行数是否与 raw 一致。技术资产逐字保留是硬约束。
  3. verbatim_ratio— 论证链节中非代码/非表格的散文行里，逐字出现在 raw 中的占比。
                     >0.6 说明散文近逐字搬运，未真消化（需人工抽查压缩重述）。

用法：
  python3 scripts/check-source-density.py --source-page wiki/sources/X.md --raw raw/X.md [--json]
退出码：0 = 行数达标（line_ratio<1）且 fence 一致；1 = 需返工；2 = 参数/文件错误。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FENCE_RE = re.compile(r"^```", re.M)
FENCED_SPAN_RE = re.compile(r"^```[^\n]*\n.*?^```\s*$", re.M | re.S)


def resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else ROOT / p


def strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            return text[end + 4 :]
    return text


def section_text(text: str, heading: str) -> str:
    """取 `## <heading>` 到下一个 `## ` 之间的文本。找不到返回空串。"""
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$\n(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1) if m else ""


def prose_lines(text: str) -> list[str]:
    """从节文本中取出非代码、非表格、非空白的散文行。"""
    text = FENCED_SPAN_RE.sub("", text)  # 去掉代码块
    lines: list[str] = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if s.startswith("|") and s.endswith("|"):  # 表格行（技术资产，不计入散文）
            continue
        if s.startswith("<!--") or s.startswith("<!-- PRIVATE"):
            continue
        lines.append(s)
    return lines


def normalize(s: str) -> str:
    """归一化：去掉所有空白/全角空白，便于逐字匹配。"""
    return re.sub(r"\s+", "", s)


def verbatim_ratio(raw_norm: str, lines: list[str]) -> float:
    """散文行中逐字出现在 raw 归一化串里的比例。"""
    if not lines:
        return 0.0
    hit = sum(1 for ln in lines if normalize(ln) in raw_norm)
    return hit / len(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Source-page compile-density signals (真编译 vs 论证链搬运).")
    ap.add_argument("--source-page", required=True, help="wiki/sources page path")
    ap.add_argument("--raw", required=True, help="raw source path")
    ap.add_argument("--json", action="store_true", help="emit JSON")
    args = ap.parse_args()

    src = resolve(args.source_page)
    raw = resolve(args.raw)
    if not src.is_file() or not raw.is_file():
        print("error: source page or raw file not found", file=sys.stderr)
        return 2

    raw_text = raw.read_text(encoding="utf-8", errors="ignore")
    page_text = src.read_text(encoding="utf-8", errors="ignore")

    raw_lines = raw_text.count("\n") + 1
    page_lines = page_text.count("\n") + 1
    line_ratio = page_lines / raw_lines

    raw_fence = len(FENCE_RE.findall(raw_text))
    page_fence = len(FENCE_RE.findall(page_text))
    fence_ok = page_fence == raw_fence

    prose = prose_lines(section_text(strip_frontmatter(page_text), "论证链"))
    vr = verbatim_ratio(normalize(strip_frontmatter(raw_text)), prose)

    density_ok = line_ratio < 1.0
    exit_code = 0 if (density_ok and fence_ok) else 1

    result = {
        "source_page": str(src.relative_to(ROOT)),
        "raw": str(raw.relative_to(ROOT)),
        "line_ratio": round(line_ratio, 3),
        "page_lines": page_lines,
        "raw_lines": raw_lines,
        "fence_parity": {"page": page_fence, "raw": raw_fence, "ok": fence_ok},
        "verbatim_ratio": round(vr, 3),
        "prose_lines_checked": len(prose),
        "signals": {
            "line_ratio_ok": density_ok,          # <1.0 硬判据
            "verbatim_flag": vr > 0.6,            # >0.6 散文近逐字，需人工抽查
        },
        "ok": exit_code == 0,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{result['source_page']}  vs  {result['raw']}")
        print(f"  行数:   {page_lines} / {raw_lines}  (ratio={line_ratio:.2f})  {'OK' if density_ok else 'FAIL: 源页行数 >= raw，散文未压缩'}")
        print(f"  fence:  {page_fence} / {raw_fence}  {'OK' if fence_ok else 'FAIL: 代码资产计数不一致'}")
        print(f"  逐字率: {vr:.0%}  ({'⚠️ 论证链散文近逐字，需压缩重述' if vr > 0.6 else 'OK: 散文已消化'})")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
