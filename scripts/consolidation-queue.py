#!/usr/bin/env python3
"""消化队列触发器（D 重编译触发的落地形态，2026-12-04c；参考 Letta dreaming 事件触发）。

比对 wiki/health/ 最近两份报告 frontmatter 的 stats（orphans / placeholder_sections），
任一阈值超出 → 落盘 wiki/health/consolidation-queue.md（孤儿清单 + ≤10 页/批建议），
coordinator 见到输出即可直接确认范围派 consolidator——消化 pass 不再依赖「人想起来」。

阈值（可 CLI 覆盖）：
  占位节增量 ▲ ≥ 10 | 孤儿增量 ▲ ≥ 5 | 孤儿存量 ≥ 30

非阻断设计：任何异常只打印提示，恒 exit 0（finish-cycle 步骤 3c 调用）。
用法：
  python3 scripts/consolidation-queue.py [--json] [--d-placeholder N] [--d-orphan N] [--min-orphan N]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEALTH = ROOT / "wiki" / "health"
QUEUE = HEALTH / "consolidation-queue.md"


def read_stats(path: Path):
    """解析报告 frontmatter 的 inline stats JSON（口径同 wiki-lint.read_prev_stats 格式 A）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None
    m = re.search(r"stats:\s*\{(.*?)\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads("{" + m.group(1) + "}")
    except Exception:
        return None


def read_orphan_list(path: Path):
    """从报告正文「## 孤儿页（N 个）」节提取 [[slug]] 清单，标注 source 孤岛。"""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return []
    m = re.search(r"^## 孤儿页.*?(?=^## |\Z)", text, re.M | re.S)
    if not m:
        return []
    out = []
    for line in m.group(0).splitlines():
        lm = re.search(r"\[\[(.+?)\]\]", line)
        if lm:
            out.append({"page": lm.group(1),
                        "source_isolated": "source 孤岛" in line})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--d-placeholder", type=int, default=10, help="占位节增量阈值")
    ap.add_argument("--d-orphan", type=int, default=5, help="孤儿增量阈值")
    ap.add_argument("--min-orphan", type=int, default=30, help="孤儿存量阈值")
    args = ap.parse_args()

    reports = sorted(HEALTH.glob("*.md"))
    reports = [f for f in reports if f.name != QUEUE.name]
    if not reports:
        if not args.json:
            print("[queue] 无健康报告，跳过（先跑 wiki-lint）")
        return 0

    cur, cur_stats = reports[-1], read_stats(reports[-1])
    if cur_stats is None:
        if not args.json:
            print(f"[queue] {cur.name} 无 stats 行，跳过")
        return 0

    prev_stats = None
    prev_name = None
    if len(reports) >= 2:
        prev_name = reports[-2].name
        prev_stats = read_stats(reports[-2])

    d_ph = (cur_stats.get("placeholder_sections", 0)
            - prev_stats.get("placeholder_sections", 0)) if prev_stats else None
    d_or = (cur_stats.get("orphans", cur_stats.get("orphan_pages", 0))
            - prev_stats.get("orphans", prev_stats.get("orphan_pages", 0))) if prev_stats else None
    orphans_n = cur_stats.get("orphans", cur_stats.get("orphan_pages", 0))
    placeholders_n = cur_stats.get("placeholder_sections", 0)

    reasons = []
    if d_ph is not None and d_ph >= args.d_placeholder:
        reasons.append(f"占位节 ▲+{d_ph}（阈值 +{args.d_placeholder}）")
    if d_or is not None and d_or >= args.d_orphan:
        reasons.append(f"孤儿 ▲+{d_or}（阈值 +{args.d_or}）")
    if orphans_n >= args.min_orphan:
        reasons.append(f"孤儿存量 {orphans_n}（阈值 ≥{args.min_orphan}）")

    triggered = bool(reasons)
    orphans = read_orphan_list(cur) if triggered else []
    # source 孤岛优先（可能藏值得提取的概念），其余按报告顺序；首批 ≤10 对齐 consolidator 纪律
    orphans.sort(key=lambda o: not o["source_isolated"])
    first_batch = [o["page"] for o in orphans[:10]]

    if triggered:
        lines = [
            "---",
            "type: machine-report",
            f"generated_by: consolidation-queue.py",
            f"source_report: {cur.name}",
            "---",
            "",
            "# 待消化队列",
            "",
            "## 触发依据",
            "",
        ]
        lines += [f"- {r}" for r in reasons]
        lines += [
            "",
            f"- 当前：orphans={orphans_n} / placeholder_sections={placeholders_n}"
            + (f"（对比 {prev_name}）" if prev_name else ""),
            "",
            "## 候选孤儿页（source 孤岛优先）",
            "",
        ]
        for o in orphans[:30]:
            tag = "（source 孤岛：有值得提取的概念）" if o["source_isolated"] else ""
            lines.append(f"- [[{o['page']}]]{tag}")
        if len(orphans) > 30:
            lines.append(f"- … 还有 {len(orphans) - 30} 个（见 {cur.name}）")
        lines += [
            "",
            "## 建议动作",
            "",
            f"coordinator 确认范围后委派 consolidator（每批 ≤10 页）；首批：",
            "",
        ]
        lines += [f"- {p}" for p in first_batch]
        lines.append("")
        QUEUE.write_text("\n".join(lines), encoding="utf-8")

    if args.json:
        print(json.dumps({
            "triggered": triggered, "reasons": reasons,
            "orphans": orphans_n, "placeholders": placeholders_n,
            "queue_file": str(QUEUE.relative_to(ROOT)) if triggered else None,
            "first_batch": first_batch,
        }, ensure_ascii=False))
    else:
        if triggered:
            print(f"[queue] 🔁 待消化队列触发：{'；'.join(reasons)}")
            print(f"[queue] 清单已落 {QUEUE.relative_to(ROOT)}（候选 {len(orphans)} 页，首批 {len(first_batch)}）")
        else:
            print(f"[queue] 未达阈值（orphans={orphans_n}, placeholders={placeholders_n}"
                  + (f", Δ占位={d_ph}, Δ孤儿={d_or}" if prev_stats else "") + "），无队列")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:  # 非阻断：异常只提示
        print(f"[queue] 异常（不阻断收尾）：{e}", file=sys.stderr)
        raise SystemExit(0)
