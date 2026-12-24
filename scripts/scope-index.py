#!/usr/bin/env python3
"""scope-index.py — 域内子索引（T2a，2026-12-04d）。

背景：wiki/index.md 已 1200+ 行平铺，人类导航失效；外部社区共识（Karpathy gist 1061
评论失败族 3 + Chroma context-rot）「scope, don't filter」——按域收窄而非事后过滤。
本库取中间态：不拆目录，按 tag 聚簇生成域内视图 wiki/index-scopes/<域>.md，
query 流程可先定位域、再在域内检索（token 与噪声双降）。

域映射 = 脚本内 DOMAINS 配置（人工可调；改动只影响视图不影响页面）。
每页按 tags 归入首个命中域（不重复出现），未命中进「其他」统计行。

用法：
  python3 scripts/scope-index.py [--json] [--domain <名字>]
退出码：0 正常；1 registry 缺失/过期（提示先 wiki-registry.py build）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / ".wiki-registry.json"
OUT_DIR = ROOT / "wiki" / "index-scopes"

# 域定义：名字 → tags 集合（命中任一即归属；顺序即优先级）
DOMAINS: dict[str, list[str]] = {
    # 顺序即归域优先级：工程线(共享页多)在前，理论线次之，研究域靠后
    "链上MEV项目（Pancake）": ["onchain-mev", "pancake", "infinity", "harness",
                                "工程效能", "reconcile", "refactor", "known-issue", "交付"],
    "MEV与链上对抗研究": ["MEV", "三明治攻击", "PBS", "最优执行", "路由", "mempool",
                          "私有内存池", "LVR", "夹子", "抢跑", "TracExp", "EvoPoC", "MEV-Search"],
    "量化交易与衍生品": ["量化交易", "永续合约", "资金费率", "做市", "风控", "回测",
                          "CEX", "ADL", "预测市场", "凸优化", "市场微结构", "订单簿",
                          "做市商", "绩效归因", "套利", "arbitrage", "CTA", "Crypto量化"],
    "DeFi与AMM研究": ["AMM", "DEX", "DeFi", "Uniswap", "集中流动性", "无常损失",
                       "CFMM", "bonding-curve", "流动性挖矿", "滑点"],
    "Arc链项目": ["arc", "Arc", "USDC", "Circle", "EVM差异", "eip-7708", "eip-1559",
                   "稳定币原生"],
    "Solana与多链技术": ["Solana", "Anchor", "PDA", "SVM", "Move", "Aptos", "Sui",
                          "多链", "跨链"],
    "支付与发卡系统（Sykka）": ["支付系统", "Sykka", "VCC", "虚拟信用卡", "卡组织", "收单",
                          "四方模式", "清算结算", "清算", "拒付", "Chargeback", "跨境支付",
                          "账务系统", "RTGS", "TCSP", "支付"],
    "钱包与密码学": ["钱包", "MPC", "MPC钱包", "嵌入式钱包", "无私钥", "passkey", "TEE",
                     "secp256k1", "门限签名", "WebAuthn", "交易所安全", "稳定币", "账户抽象", "秘密分享"],
    "TapeOut与链上计算": ["TapeOut", "网表协议", "BEP-652", "LATCH", "REF", "链上计算",
                          "ecrecover", "电路设计"],
    "AI战略与Agent": ["ai战略", "agent架构", "LLM", "上下文工程", "上下文压缩", "token",
                      "agent", "AI", "claude-code", "pi", "多agent系统", "autoresearch",
                      "认知表现", "AI编程"],
    "技术面试与后端": ["面试", "求职", "金融科技工程", "钱包后端", "MySQL", "Redis",
                       "Kafka", "分布式", "系统设计", "高并发", "软件架构", "垃圾回收",
                       "整洁架构", "设计模式", "JVM"],
    "内容与写作管线": ["公众号", "公众号文章", "写作", "声纹卡", "内容管线", "科普",
                       "内化输出", "待发布", "ai内容", "平台治理"],
    "创业与管理心法": ["创业", "团队", "管理", "销售", "招聘", "职场", "Lazycat",
                       "lazycat", "廖桐浪", "心境", "心法"],
}

TYPE_ORDER = ["concept", "source", "entity", "synthesis", "note", "project", "decision"]
TYPE_LABEL = {"concept": "概念", "source": "源页", "entity": "实体",
              "synthesis": "综合", "note": "笔记", "project": "项目", "decision": "决策"}


def domain_health(assigned: dict, unassigned_pages: list, all_pages: list):
    """词表漂移探测器（纯自动信号，调域仍需人工拍板）：
    ① 拆域信号：域内两高频 tag（各≥5 页）零共现 → 混装（本次 面试×创业 即此类）
    ② 新域候选：有 tag 但未归任何域的页，tag 频次≥8 → 词表缺项
    ③ 零 tag 欠账：无 tag 页计数（scope 覆盖上限问题，非词表问题）"""
    from collections import Counter
    sugg = []
    # 全局：tag → 该 tag 所有页面的 tag 并集（桥接判据用）
    tag_union: dict[str, set] = {}
    for p in all_pages:
        tg = set(p.get("tags") or set())
        for t in tg:
            tag_union.setdefault(t, set()).update(tg)
    for d, plist in assigned.items():
        if len(plist) < 12:
            continue
        cnt = Counter()
        pages_by_tag = {}
        for p in plist:
            for t in (p.get("tags") or set()):
                cnt[t] += 1
                pages_by_tag.setdefault(t, set()).add(p["slug"])
        hot = [t for t, n in cnt.items() if n >= 8]
        pairs = []
        for i in range(len(hot)):
            for j in range(i + 1, len(hot)):
                a, b = hot[i], hot[j]
                if pages_by_tag[a] & pages_by_tag[b]:
                    continue  # 有页同时带两标 → 同簇
                if min(len(a), len(b)) >= 3 and (a.lower() in b.lower() or b.lower() in a.lower()):
                    continue  # 同义写法（MEV vs onchain-mev 类）不算混装
                if tag_union.get(a, set()) & tag_union.get(b, set()):
                    continue  # 存在桥接 tag（如 永续合约 同连 资金费率/Uniswap）→ 同域
                pairs.append((a, b, cnt[a], cnt[b]))
        # 只报最大的两个互斥簇（a 与多个 b 零共现时取频次最高对），降噪
        reported = set()
        for a, b, na, nb in sorted(pairs, key=lambda x: -min(x[2], x[3])):
            if a in reported or b in reported:
                continue
            reported.update((a, b))
            sugg.append(f"【拆域】「{d}」：tag「{a}」({na}页) ×「{b}」({nb}页) 零共现，疑混装可拆")
    known = set()
    for dtags in DOMAINS.values():
        known.update(dtags)
    orphan_cnt = Counter()
    for p in unassigned_pages:
        for t in (p.get("tags") or set()):
            if t not in known:
                orphan_cnt[t] += 1
    for t, n in orphan_cnt.most_common(4):
        if n >= 8:
            sugg.append(f"【新域/补词】未归域页高频 tag「{t}」({n}页)——可独立成域或并入现有域词表")
    zero = sum(1 for p in all_pages if not (p.get("tags") or set()))
    if zero:
        sugg.append(f"【补 tag 欠账】{zero} 页零 tag（不受 scope-index 管辖，靠编译/批处理回填）")
    return sugg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--domain", help="只重建单域")
    args = ap.parse_args()

    if not REGISTRY.exists():
        print("registry 缺失：先跑 python3 scripts/wiki-registry.py build", file=sys.stderr)
        return 1
    reg = json.loads(REGISTRY.read_text(encoding="utf-8"))
    pages = reg["pages"]
    pages_list = list(pages.values()) if isinstance(pages, dict) else pages

    assigned: dict[str, list[dict]] = {d: [] for d in DOMAINS}
    unassigned_pages: list[dict] = []
    slug2dom: dict[str, str] = {}
    for p in pages_list:
        if p["slug"] == "index" or "health" in p["slug"] or "index-scopes" in p["slug"]:
            continue
        tags = set(p.get("tags") or [])
        hit = None
        for d, dtags in DOMAINS.items():
            if tags & set(dtags):
                hit = d
                break
        if hit:
            assigned[hit].append(p)
            slug2dom[p["slug"]] = hit
        else:
            unassigned_pages.append(p)
    # 第二跳：零归属页若被已归属页链接（如公众号 hub），随引用方归域（inbound 继承）
    inbound_dom: dict[str, str] = {}
    for p in pages_list:
        d = slug2dom.get(p["slug"])
        if not d:
            continue
        for link in set(p.get("wikilinks") or []):
            inbound_dom.setdefault(link.split("/")[-1], d)
    still = []
    for p in unassigned_pages:
        d = inbound_dom.get(p["slug"].split("/")[-1])
        if d:
            assigned[d].append(p)
            slug2dom[p["slug"]] = d
        else:
            still.append(p)
    other = len(still)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    SUM_DIR = OUT_DIR / "域摘要"  # consolidator 维护；存在则注入视图头部，重生成不覆盖
    today = date.today().isoformat()
    out = {}
    for d, plist in assigned.items():
        if args.domain and d != args.domain:
            continue
        lines = ["---", "type: machine-report", f"generated: {today}",
                 "generated_by: scope-index.py", "---", "",
                 f"# 域内索引：{d}", "",
                 f"> 共 {len(plist)} 页。机器生成，勿手工编辑（域摘要除外，源文件见 域摘要/{d}.md）；口径 = frontmatter tags 命中本域词表。",
                 "> 导航：域内检索用 `wiki_query`/`wiki-registry.py query`，本页只做目录。", ""]
        sum_path = SUM_DIR / f"{d}.md"
        if sum_path.exists():
            block = sum_path.read_text(encoding="utf-8").strip()
            if block:
                lines += ["## 域摘要", "", block, "", "---", ""]
        by_type: dict[str, list[dict]] = {}
        for p in plist:
            by_type.setdefault(p.get("type", "other"), []).append(p)
        for t in TYPE_ORDER + sorted(set(by_type) - set(TYPE_ORDER)):
            grp = by_type.get(t) or []
            if not grp:
                continue
            grp.sort(key=lambda x: x["slug"])
            lines.append(f"## {TYPE_LABEL.get(t, t)}（{len(grp)}）")
            lines.append("")
            for p in grp:
                stem = p["slug"].split("/")[-1]
                summ = (p.get("summary") or "").strip().replace("\n", " ")
                summ = summ[:60] + "…" if len(summ) > 60 else summ
                lines.append(f"- [[{stem}]]" + (f" — {summ}" if summ else ""))
            lines.append("")
        (OUT_DIR / f"{d}.md").write_text("\n".join(lines), encoding="utf-8")
        out[d] = len(plist)

    summary_path = OUT_DIR / "README.md"
    rl = ["---", "type: machine-report", f"generated: {today}", "---", "",
          "# 域内子索引（scope views）", "",
          "| 域 | 页数 | 视图 |", "|---|---|---|"]
    for d, n in out.items():
        rl.append(f"| {d} | {n} | [{d}.md]({d}.md) |")
    rl.append(f"| （未归属） | {other} | — |")
    health = domain_health(assigned, [p for p in unassigned_pages
                                      if p["slug"] not in slug2dom], pages_list)
    rl += ["", "## 词表健康（自动探测，调域人工拍板）", ""]
    rl += ([f"- {s}" for s in health] if health else ["- ✓ 无拆域/新域信号，零共现对未检出"])
    rl += ["", "词表配置见 scripts/scope-index.py DOMAINS。"]
    summary_path.write_text("\n".join(rl) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps({"domains": out, "unassigned": other,
                          "total_assigned": sum(out.values())}, ensure_ascii=False))
    else:
        n_act = sum(1 for s in health if s.startswith("【拆域】") or s.startswith("【新域"))
        print(f"[scope] {len(out)} 域共 {sum(out.values())} 页，未归属 {other} → wiki/index-scopes/"
              + (f"｜⚠️ 词表信号 {n_act} 条待裁决（见 README 词表健康节）" if n_act else "｜词表健康 ✓"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
