#!/usr/bin/env python3
"""run-eval.py — 金标回归题集运行器（T2b，契约见 eval/README.md）。

每题：wiki-registry query → top-10 → hit@10（expected_pages 任一命中）；
自足率代理：命中页在 wiki/.claims/ 有登记锚 → 该题「可自足」。
产出 eval/report-<date>.md + 控制台摘要。非阻断（恒 exit 0）。

用法：
  python3 eval/run-eval.py [--json] [--topk N]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "eval" / "golden.jsonl"
CLAIMS_DIR = ROOT / "wiki" / ".claims"
REPORT = ROOT / "eval" / f"report-{date.today().isoformat()}.md"


def query_topk(question: str, topk: int) -> list[str]:
    r = subprocess.run([sys.executable, "scripts/wiki-registry.py", "query", question],
                       cwd=ROOT, capture_output=True, text=True)
    slugs = re.findall(r"\[\[([^\]|]+?)\]\]", r.stdout)
    seen, out = set(), []
    for s in slugs:
        if s not in seen:
            seen.add(s)
            out.append(s)
        if len(out) >= topk:
            break
    return out


def claim_pages() -> set[str]:
    have = set()
    for fp in CLAIMS_DIR.glob("*.jsonl"):
        for line in fp.read_text(encoding="utf-8").splitlines():
            try:
                c = json.loads(line)
            except json.JSONDecodeError:
                continue
            pg = str(c.get("page", "")).split("/")[-1]
            if pg:
                have.add(pg)
    return have


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--topk", type=int, default=10)
    args = ap.parse_args()

    if not GOLDEN.exists():
        print("eval/golden.jsonl 不存在", file=sys.stderr)
        return 1
    cpages = claim_pages()
    rows, hits, selfsuf = [], 0, 0
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        q = json.loads(line)
        top = query_topk(q.get("query") or q["question"], args.topk)
        stems = {t.split("/")[-1] for t in top}
        hit = bool(stems & set(q["expected_pages"]))
        suf = hit and bool(stems & cpages)
        hits += hit
        selfsuf += suf
        rows.append({"question": q["question"], "hit": hit, "self_sufficient": suf,
                     "top": list(stems)[:5]})

    n = max(len(rows), 1)
    if not rows:
        print('golden.jsonl 无题目（骨架空集），跳过')
        return 0
    lines = [f"# 金标回归报告 — {date.today()}", "",
             f"- 题数：{n} | hit@{args.topk}：**{hits}/{n}**"
             f"（{hits/n*100:.0f}%）| 自足率代理：**{selfsuf}/{n}**",
             f"- claims 锚覆盖页：{len(cpages)}", "",
             "| 题目 | hit | 自足 | top 命中 |", "|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['question'][:38]} | {'✅' if r['hit'] else '❌'}"
                     f" | {'✅' if r['self_sufficient'] else '—'} | {', '.join(r['top'][:3])} |")
    lines += ["", "> 判据与纪律见 eval/README.md；hit 率下降 = 编译破坏导航，先修再 commit。"]
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps({"n": n, "hit_at_k": hits, "self_sufficient": selfsuf,
                          "topk": args.topk, "rows": rows}, ensure_ascii=False))
    else:
        print(f"[eval] hit@{args.topk} {hits}/{n}（{hits/n*100:.0f}%）"
              f"| 自足率代理 {selfsuf}/{n} → {REPORT.relative_to(ROOT)}")
        for r in rows:
            if not r["hit"]:
                print(f"  ❌ MISS: {r['question']}（top: {', '.join(r['top'][:3])}）")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print(f"[eval] 异常（不阻断）：{e}", file=sys.stderr)
        sys.exit(0)
