#!/usr/bin/env python3
"""claims-check.py — B 阶段 claims 机检：校验 wiki/.claims/*.jsonl 的证据锚完好性 + 时间判据。

B 阶段设计（2026-12-04，见 wiki/notes/engineering/wiki-lint 矛盾检测子串误判+claims 机制落地记录）：
等 .claims 积累 ≥30 条后实施；SWS 四批后已达 82+ 条，触发条件满足。

每条 claim 校验四项：
  1. evidence.file 存在（相对仓库根）
  2. evidence.lines 区间合法且不超文件行数
  3. evidence.quote 去空白归一后能在锚点窗口（或全文）寻回——口径与 apply-changelog.py 一致
  4. claim.page（宿主/出处页）在 wiki/ 可解析

时间判据（T1，2026-12-04d，Zep/Graphiti 式有效期窗口）：
  claim 可选字段 valid_until: YYYY-MM-DD（时效性主张：价格/政策/版本/审计结论）
  · 已过期 → 计入 expired（建议补源或打 supersede 戳，非断链不阻断）
  · 同页+同 type 的多条 claim（冲突候选组）：若较早条 valid_until < 较晚条 _ts →
    判「时序取代」（supersede）而非矛盾，不计入待裁决冲突；无有效期重叠才进人工裁决清单。

退出码：0 = 全部通过或仅告警；--strict 时有断链则 1。finish-cycle 以非阻断模式接入。

用法：
  python3 scripts/claims-check.py [--json] [--strict] [--file <slug.jsonl>]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLAIMS_DIR = ROOT / "wiki" / ".claims"
WIKI = ROOT / "wiki"

_norm = lambda s: re.sub(r"[\s`*_]+", "", s)  # 连同行内代码/强调符：quote 跨 code span 边界不应误断（2026-12-04 首跑发现）


def resolve_page(page: str) -> Path | None:
    """claim.page（slug 或 dir/slug）→ wiki 路径。"""
    if not page:
        return None
    cand = WIKI / page if "/" in page else None
    if cand and cand.with_suffix(".md").exists():
        return cand.with_suffix(".md")
    stem = page.split("/")[-1]
    for p in WIKI.rglob("*.md"):
        if ".changelog" in p.parts or "health" in p.parts or "index-scopes" in p.parts:
            continue
        if p.stem == stem:
            return p
    return None


def check_claim(c: dict) -> list[str]:
    warns: list[str] = []
    ev = c.get("evidence") or {}
    f = ev.get("file", "")
    rng = str(ev.get("lines", ""))
    quote = ev.get("quote", "")
    path = (ROOT / f) if f else None
    if not path or not path.exists():
        alt = resolve_page(f.split("/")[-1].removesuffix(".md")) if f else None
        if alt:
            path = alt
        else:
            warns.append(f"evidence.file 不存在: {f}")
            path = None
    if path:
        text = path.read_text(encoding="utf-8", errors="replace")
        file_lines = text.splitlines()
        lo, hi = 1, len(file_lines)
        if rng:
            try:
                if "-" in rng:
                    lo, hi = (int(x) for x in rng.split("-", 1))
                else:
                    lo = hi = int(rng)
            except ValueError:
                warns.append(f"evidence.lines 无法解析: {rng}")
                lo, hi = 1, len(file_lines)
            if hi > len(file_lines):
                warns.append(f"evidence.lines {rng} 超文件行数 {len(file_lines)}")
                hi = len(file_lines)
        if quote:
            window = "\n".join(file_lines[max(lo - 1, 0): min(hi, len(file_lines))])
            if _norm(quote) not in _norm(window) and _norm(quote) not in _norm(text):
                warns.append(f"quote 锚点未寻回（可能页已改写，file={f}）")
    page = c.get("page", "")
    if page and resolve_page(page) is None:
        warns.append(f"page 不可解析: {page}")
    return warns


def _d(s) -> date | None:
    s = str(s or "")[:10]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _sim(a: str, b: str) -> float:
    """3-gram Jaccard：粗判两条 claim 是否同一主语/谓语的断言（免 LLM）。"""
    g = lambda s: {s[i:i+3] for i in range(max(len(s) - 2, 0))}
    A, B = g(_norm(a)), g(_norm(b))
    return len(A & B) / len(A | B) if A | B else 0.0


def temporal_analysis(claims: list[dict]) -> dict:
    """T1 时间判据：过期检测 + 冲突候选组（重叠才报，Zep 式）。"""
    today = date.today()
    expired = []
    for c in claims:
        vu = _d(c.get("valid_until"))
        if vu and vu < today:
            expired.append({"file": c["_src"], "idx": c["_idx"],
                            "claim": (c.get("claim") or "")[:40],
                            "valid_until": vu.isoformat(),
                            "age_days": (today - vu).days})
    groups: dict[tuple, list[dict]] = {}
    for c in claims:
        if c.get("page"):
            groups.setdefault((c["page"], c.get("type", "")), []).append(c)
    conflicts, supersedes = [], []
    for (page, ctype), cs in groups.items():
        if len(cs) < 2 or not ctype:
            continue
        cs = sorted(cs, key=lambda x: str(x.get("_ts", "")))
        # 同组内任意对：文本相似（疑似同断言）才算冲突候选，否则噪声
        for i in range(len(cs)):
            for j in range(i + 1, len(cs)):
                old, new = cs[i], cs[j]
                if _sim(old.get("claim", ""), new.get("claim", "")) < 0.3:
                    continue
                vu, ts_new = _d(old.get("valid_until")), _d(new.get("_ts"))
                pair = {"page": page, "type": ctype,
                        "older": (old.get("claim") or "")[:50],
                        "newer": (new.get("claim") or "")[:50]}
                if vu and ts_new and ts_new > vu:
                    supersedes.append({**pair, "note": f"旧条有效期至 {vu}，新条登记已过期——时序取代，非矛盾"})
                else:
                    conflicts.append(pair)
    return {"expired": expired, "conflict_candidates": conflicts,
            "temporal_supersedes": supersedes}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="有断链时 exit 1")
    ap.add_argument("--file", help="只检某个 <slug>.jsonl")
    args = ap.parse_args()

    files = [CLAIMS_DIR / args.file] if args.file else sorted(CLAIMS_DIR.glob("*.jsonl"))
    total, ok, broken = 0, 0, []
    all_claims: list[dict] = []
    for fp in files:
        if not fp.exists():
            print(f"Error: {fp} not found", file=sys.stderr)
            return 1
        for i, line in enumerate(fp.read_text(encoding="utf-8").splitlines()):
            if not line.strip():
                continue
            total += 1
            try:
                c = json.loads(line)
            except json.JSONDecodeError as e:
                broken.append({"file": fp.name, "idx": i, "warns": [f"JSON 解析失败: {e}"]})
                continue
            c["_src"], c["_idx"] = fp.name, i
            all_claims.append(c)
            ws = check_claim(c)
            if ws:
                broken.append({"file": fp.name, "idx": i,
                               "claim": (c.get("claim") or "")[:40], "warns": ws})
            else:
                ok += 1

    result = {"total": total, "ok": ok, "broken": len(broken),
              "details": broken}
    temp = temporal_analysis(all_claims)  # 恒计算：零成本
    result["temporal"] = temp
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"[claims] 共 {total} 条，完好 {ok}，断链 {len(broken)}")
        for b in broken:
            print(f"  ⚠️ {b['file']}#{b['idx']} {(b.get('claim') or '')[:30]}: {'; '.join(b['warns'])}")
        if temp["expired"]:
            print(f"[claims] 时间判据：过期 {len(temp['expired'])} 条（补源或打 supersede 戳）")
            for e in temp["expired"][:10]:
                print(f"  ⏳ {e['file']}#{e['idx']} {e['claim']}（到期 {e['valid_until']}，已过 {e['age_days']} 天）")
        if temp["conflict_candidates"]:
            print(f"[claims] 冲突候选 {len(temp['conflict_candidates'])} 组（同页同 type 且时间重叠，人工裁决）")
            for cc in temp["conflict_candidates"][:10]:
                print(f"  ⚔️ {cc['page']} [{cc['type']}] 「{cc['older']}」vs「{cc['newer']}」")
        if temp["temporal_supersedes"]:
            print(f"[claims] 时序取代 {len(temp['temporal_supersedes'])} 对（有效期不重叠，免裁决）")
            for s in temp["temporal_supersedes"][:10]:
                print(f"  ✅→❌ {s['page']} [{s['type']}] {s['note']}")
    if broken and args.strict:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
