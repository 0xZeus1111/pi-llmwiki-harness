#!/usr/bin/env python3
"""消化队列触发器（D 重编译触发的落地形态，2026-12-04c；参考 Letta dreaming 事件触发）。

比对 wiki/health/ 最近两份报告 frontmatter 的 stats（orphans / placeholder_sections），
任一阈值超出 → 落盘 wiki/health/consolidation-queue.md（孤儿清单 + ≤10 页/批建议），
coordinator 见到输出即可直接确认范围派 consolidator——消化 pass 不再依赖「人想起来」。

阈值（可 CLI 覆盖）：
  占位节增量 ▲ ≥ 10 | 孤儿增量 ▲ ≥ 5 | 孤儿存量 ≥ 30

hub 覆盖检查（2026-12-04e）：目录型 hub（synthesis 且名字含 索引/全景/总览/全览/盘点/
目录/图谱/导读，且出站 ≥8 其中 ≥50% 指向源/笔记/项目/决策页）与候选孤儿 tags 宽松
相交且尚未挂它 → 清单行标「🗂 建议入《X》」；hub 未覆盖的 tag 聚集（≥5 孤岛）单列
「建 hub 候选」节。建 hub 仍人工拍板（策展原则），入 hub 为自动建议。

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
    """解析报告 frontmatter stats：格式 A inline JSON / 格式 B 块状 YAML（口径同 wiki-lint）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None
    m = re.search(r"stats:\s*\{(.*?)\}", text, re.DOTALL)
    if m:
        try:
            return json.loads("{" + m.group(1) + "}")
        except Exception:
            pass
    m2 = re.search(r"^stats:\s*\n((?:[ \t]+[A-Za-z_]+:.*\n?)+)", text, re.M)
    if m2:
        stats = {}
        for line in m2.group(1).splitlines():
            k, _, v = line.partition(":")
            k, v = k.strip(), v.strip()
            stats[k] = int(v) if v.lstrip("-").isdigit() else v
        return stats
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


def load_hub_index():
    """registry → (hubs, tags_by_stem)。registry 缺失/异常返回空，不影响主流程。"""
    reg_f = ROOT / ".wiki-registry.json"
    if not reg_f.exists():
        return [], {}
    try:
        reg = json.loads(reg_f.read_text(encoding="utf-8"))
        pages = reg["pages"]
        pages = pages if isinstance(pages, list) else list(pages.values())
    except Exception:
        return [], {}
    types = {p["slug"].split("/")[-1]: p.get("type", "") for p in pages}
    hubs = []
    tags_by_stem: dict[str, set] = {p["slug"].split("/")[-1]: set(p.get("tags") or [])
                                    for p in pages}
    for p in pages:
        stem = p["slug"].split("/")[-1]
        if p.get("type") != "synthesis":
            continue
        if not re.search(r"索引|全景|总览|全览|盘点|目录|图谱|导读", stem):
            continue  # 目录型名字门槛
        links = {str(l).split("/")[-1] for l in (p.get("wikilinks") or [])}
        leafy = sum(1 for l in links
                    if types.get(l) in ("note", "source", "project", "decision"))
        if len(links) >= 8 and leafy * 2 >= len(links):
            hubs.append({"stem": stem, "tags": tags_by_stem[stem], "links": links})
    return hubs, tags_by_stem


def _tag_overlap(a: set, b: set):
    """宽松相交：完全相等或包含且较短词 ≥4 字（onchain-mev ✓；钱包/钱包后端 ✗）。"""
    hits = []
    for t in a:
        for u in b:
            if t == u or (min(len(t), len(u)) >= 4 and (t in u or u in t)):
                hits.append(t if t == u else f"{t}↔{u}")
    return hits[:3]


def hub_suggestion(page_stem: str, hubs, tags_by_stem) -> str:
    pt = tags_by_stem.get(page_stem) or set()
    if not pt:
        return ""
    for h in hubs:
        if page_stem in h["links"]:
            continue
        ov = _tag_overlap(pt, h["tags"])
        if ov:
            return f" 🗂 建议入《{h['stem']}》（tag 命中 {'、'.join(ov)}）"
    return ""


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

    orphans_n = cur_stats.get("orphans", 0)
    placeholders_n = cur_stats.get("placeholder_sections", 0)
    d_ph = (placeholders_n - prev_stats.get("placeholder_sections", 0)) if prev_stats else None
    d_or = (orphans_n - prev_stats.get("orphans", 0)) if prev_stats else None

    reasons = []
    if d_ph is not None and d_ph >= args.d_placeholder:
        reasons.append(f"占位节 ▲+{d_ph}（阈值 +{args.d_placeholder}）")
    if d_or is not None and d_or >= args.d_orphan:
        reasons.append(f"孤儿 ▲+{d_or}（阈值 +{args.d_orphan}）")
    if orphans_n >= args.min_orphan:
        reasons.append(f"孤儿存量 {orphans_n}（阈值 ≥{args.min_orphan}）")

    triggered = bool(reasons)
    orphans = read_orphan_list(cur) if triggered else []
    hubs, tags_by_stem = load_hub_index()
    # source 孤岛优先（可能藏值得提取的概念），其余按报告顺序；首批 ≤10 对齐 consolidator 纪律
    orphans.sort(key=lambda o: not o["source_isolated"])
    first_batch = [o["page"] for o in orphans[:10]]
    n_hub = sum(1 for o in orphans if hub_suggestion(o["page"], hubs, tags_by_stem))

    if triggered:
        lines = [
            "---",
            "type: machine-report",
            "generated_by: consolidation-queue.py",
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
            lines.append(f"- [[{o['page']}]]{tag}{hub_suggestion(o['page'], hubs, tags_by_stem)}")
        if len(orphans) > 30:
            lines.append(f"- … 还有 {len(orphans) - 30} 个（见 {cur.name}）")
        lines += ["", "## 建 hub 候选（域有聚集、无目录页）", ""]
        hub_tags_all = set().union(*[h["tags"] for h in hubs]) if hubs else set()
        cluster: dict[str, int] = {}
        for o in orphans:
            for t in (tags_by_stem.get(o["page"]) or set()):
                if t not in hub_tags_all:
                    cluster[t] = cluster.get(t, 0) + 1
        strong = sorted(((t, n) for t, n in cluster.items() if n >= 5), key=lambda x: -x[1])[:6]
        if strong:
            for t, n in strong:
                lines.append(f"- tag「{t}」下 {n} 个孤岛无目录归属——建议建 hub（人工拍板）")
        else:
            lines.append("（无显著聚集）")
        lines += [
            "",
            "## 建议动作",
            "",
            "coordinator 确认范围后委派 consolidator（每批 ≤10 页）；行内 🗂 建议经 operations add-link 重放；首批：",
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
            "first_batch": first_batch, "hub_suggestions": n_hub,
        }, ensure_ascii=False))
    else:
        if triggered:
            print(f"[queue] 🔁 待消化队列触发：{'；'.join(reasons)}")
            extra = f"，其中 {n_hub} 页附 🗂 hub 入集建议" if n_hub else ""
            print(f"[queue] 清单已落 {QUEUE.relative_to(ROOT)}（候选 {len(orphans)} 页，首批 {len(first_batch)}{extra}）")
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
