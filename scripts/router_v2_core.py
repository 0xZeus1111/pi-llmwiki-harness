#!/usr/bin/env python3
"""RoutingGraph v2 核心算法 demo —— 可达性与搜索空间分离。

对应 synthesis: wiki/synthesis/RoutingGraph重构-可达性与搜索空间分离.md
对照 v1:     scripts/router_mvp.py（core/tail 劈分 + Shortcut 索引 + Hub 闸门）

三层职责（本文件只体现核心算法，定价层只保留精确复合求值）：

  结构层 —— 单一全量邻接表（所有非 BLOCKED 池）。
             可达性 = 构造保证：任何非毒池代币都可作为端点被路由到。
             trust 轴 = 唯一硬闸（BLOCKED 整池不进图）。
             liquid 轴 = 只有"优先级"语义（展开排序），没有"可见性"语义。
             ★ v1 的 core_adj/tail_adj 劈分、tail_adj_pools、Shortcut 索引、
               Hub 闸门全部不存在——没有剪掉任何东西，就不需要补偿。

  搜索层 —— 度数自适应有界搜索（分层 balance relaxation + Top-N bucket）：
             · relax 传播真实余额（get_amount_out），不是抽象边权——
               金额依赖被精确处理，无需 log 近似
             · 每节点桶保留 top_n 条最优前缀——成本上界 O(轮×E×top_n)
             · fanout_cap：高度数节点只展开 weight 前 K 条边——
               爆炸点在 Hub 度数（实测平方增长），预算花在 Hub；
               衰减 meme 的邻域只有 2-4 条边，天然穷举（免费保完备）
             · hops_ok（transit 资格）保留——角色感知的正确落点：
               约束中间跳，不约束端点

  定价层 —— 精确复合求值（逐跳 get_amount_out 复合），按 amount_out 排序返回。
             （v1 的支配剪枝/交叉点分档/water-filling 与本重构正交，此处从略。）

运行：python3 scripts/router_v2_core.py
"""
from __future__ import annotations

from dataclasses import dataclass, field
from collections import defaultdict
import random
import time

# ----------------------------------------------------------------------------
# 基础常量（与 v1 同尺度约定：整数定点）
# ----------------------------------------------------------------------------
SCALE, FEE_DEN = 10**18, 10_000
K, M, B = 10**3, 10**6, 10**9
Tok = type("Tok", (), {"K": K * SCALE, "M": M * SCALE, "B": B * SCALE})


class Trust:
    CORE, PROBATION, BLOCKED = "CORE", "PROBATION", "BLOCKED"


class Liquid:
    # v1 的 TAIL 在这里改名为 SHALLOW：语义从"退出主搜索"降为"排序靠后"
    DEEP, MID, SHALLOW = "DEEP", "MID", "SHALLOW"


_LIQUID_W = {Liquid.DEEP: 1.0, Liquid.MID: 0.6, Liquid.SHALLOW: 0.3}


# ----------------------------------------------------------------------------
# 结构层
# ----------------------------------------------------------------------------
@dataclass
class Verdict:
    trust: str = Trust.CORE
    liquid: str = Liquid.DEEP

    @property
    def blocked(self) -> bool:
        return self.trust is Trust.BLOCKED

    @property
    def weight(self) -> float:
        return 0.0 if self.blocked else _LIQUID_W[self.liquid]


@dataclass
class Pool:
    addr: str
    t0: str
    t1: str
    r0: int
    r1: int
    fee: int = 9970                     # 9970/10000 = 0.30%
    verdict: Verdict = field(default_factory=Verdict)

    def out(self, token_in: str, x: int) -> int:
        """CPMM 精确报价。x 与返回值同尺度。"""
        if x <= 0:
            return 0
        rin, rout = (self.r0, self.r1) if token_in == self.t0 else (self.r1, self.r0)
        xf = x * self.fee
        return xf * rout // (rin * FEE_DEN + xf)

    def other(self, t: str) -> str:
        return self.t1 if t == self.t0 else self.t0


@dataclass
class Edge:
    pool: Pool
    src: str
    dst: str


class RoutingGraph:
    """单一全量邻接表。没有第二张表，没有谁被踢出去。"""

    def __init__(self, pools: list[Pool]):
        self.adj: dict[str, list[Edge]] = defaultdict(list)
        self.deg: dict[str, set[str]] = defaultdict(set)
        for p in pools:
            if p.verdict.blocked:                       # trust 轴 = 唯一硬闸
                continue
            self.adj[p.t0].append(Edge(p, p.t0, p.t1))
            self.adj[p.t1].append(Edge(p, p.t1, p.t0))
            self.deg[p.t0].add(p.t1)
            self.deg[p.t1].add(p.t0)
        self._sorted: dict[str, list[Edge]] = {}

    def edges_from(self, tok: str) -> list[Edge]:
        """展开顺序按 weight 降序——liquid 轴的新语义：先看谁，不是看得见谁。"""
        if tok not in self._sorted:
            self._sorted[tok] = sorted(self.adj[tok],
                                       key=lambda e: -e.pool.verdict.weight)
        return self._sorted[tok]

    def hops_ok(self, tok: str) -> bool:
        """中间跳资格（角色感知的正确用法）：度数 ≥2 才能当桥；端点不受此限。"""
        return len(self.deg.get(tok, ())) >= 2


# ----------------------------------------------------------------------------
# 搜索层 + 定价层（精确复合求值内嵌在 relax 里）
# ----------------------------------------------------------------------------
def search_routes(g: RoutingGraph, token_in: str, token_out: str, amount: int, *,
                  max_hops: int = 3, top_n: int = 8,
                  fanout_cap: int = 12) -> tuple[list[tuple[int, tuple[Edge, ...]]], dict]:
    """分层 balance relaxation：轮 = 跳数；每节点 Top-N bucket；度数自适应扇出帽。

    返回 (按 amount_out 降序的 [(amount_out, path)], stats)。
    """
    stats = {"quotes": 0, "fanout_capped": []}

    def ptoks(path) -> frozenset:
        return frozenset((token_in,)) | {e.dst for e in path}

    best: dict[str, list] = {token_in: [(amount, ())]}
    cur: dict[str, list] = {token_in: [(amount, ())]}

    for _ in range(max_hops):
        nxt: dict[str, list] = defaultdict(list)
        for u, entries in cur.items():
            edges = g.edges_from(u)
            if len(edges) > fanout_cap:                 # 预算：weight 优先截断
                stats["fanout_capped"].append((u, len(edges)))
                edges = edges[:fanout_cap]
            for e in edges:
                v = e.dst
                if v == token_in:
                    continue
                terminal = (v == token_out)             # 端点不受 hops_ok 限制
                if not terminal and not g.hops_ok(v):
                    continue
                for amt, path in entries:
                    if v in ptoks(path):                # token 不重访
                        continue
                    out = e.pool.out(e.src, amt)        # ← 定价层：真实余额传播
                    stats["quotes"] += 1
                    if out <= 0:
                        continue
                    entry = (out, path + (e,))
                    if terminal:
                        best.setdefault(v, []).append(entry)
                    else:
                        nxt[v].append(entry)
        for v, lst in nxt.items():                      # 桶合并 + 截断到 top_n
            lst.sort(key=lambda t: -t[0])
            keep = lst[:top_n]
            best[v] = sorted(best.get(v, []) + keep, key=lambda t: -t[0])[:top_n]
            nxt[v] = keep
        cur = dict(nxt)
        if not cur:
            break

    finals = sorted(best.get(token_out, []), key=lambda t: -t[0])[:top_n]
    return finals, stats


def fmt_path(token_in: str, path: tuple[Edge, ...]) -> str:
    parts, tok = [token_in], token_in
    for e in path:
        tok = e.dst
        parts.append(f"-[{e.pool.addr}]-> {tok}")
    return " ".join(parts)


# ==============================================================================
# Part 2 · 拆单层（③）：分层 DAG + 成对转移 water-filling
# 设计来源：wiki/synthesis/拆单层设计-分层DAG结构与water-filling内核.md
#
#   Phase A  Top-N 候选 → (token, depth) 分层 DAG
#            ★ 共享前缀自动合并为同一条边——独立路径 split 模型表达不了
#              "前半段共用一笔量吃深池、后段分叉"，DAG 结构性正确
#   精修     成对转移 water-filling：
#            · 边际 = CPMM 闭式解析导数 × 下游节点转换率 ρ   ← water-filling 内核
#            · 休眠边按 0+ 瞬时边际参与排序（修冷启动唤醒）   ← 借 evm
#            · 每步完整重模拟、严格改善才接受（单调性护栏）    ← 借 evm
#   裁掉     外层 x* prescan——RFQ 订单金额给定（套利才需要搜总投入）
#   未含     gas 净额准则、Phase D 编码校验链（demo 从略；接入点：接受
#            准则从 total > best 改为 total − gas×活跃边数 > best，见 synthesis）
# ==============================================================================
def _marginal_cpmm(rin: int, rout: int, x: int, fee: int) -> float:
    """d(out)/dx 的闭式解——water-filling 的解析边际（替换 evm 的有限差分）。"""
    f = fee / FEE_DEN
    return f * rout * rin / (rin + x * f) ** 2


def _layered_dag(routes, token_in: str):
    """Top-N 路径 → 分层 DAG：节点 = (token, depth)。

    同 (dst, depth, pool) 的边去重合并——多条候选的公共前缀在图上就是
    同一条边，分流决策落在分叉点，而非重复的独立路径上。
    """
    out_edges: dict[tuple, list[Edge]] = {}
    nodes = {(token_in, 0)}
    seen = set()
    for _, path in routes:
        tok, depth = token_in, 0
        for e in path:
            key = (e.dst, depth + 1, e.pool.addr)
            if key not in seen:
                seen.add(key)
                out_edges.setdefault((tok, depth), []).append(e)
            nodes.add((e.dst, depth + 1))
            tok, depth = e.dst, depth + 1
    topo = sorted(nodes, key=lambda n: (n[1], n[0]))  # (depth, token) ⇒ 确定性拓扑序
    # 只按 depth 会退化为 set 哈希序打破同深度平局——跨进程 PYTHONHASHSEED 不同
    # 导致分叉点探索顺序漂移、split 结果不确定（实测 3.285B 在 ±37M 间抖动）
    return out_edges, topo


def _simulate(out_edges, topo, ratios, token_in: str, token_out: str, amount):
    """前向重模拟（每次候选转移都全量跑——护栏的代价，也是正确性的来源）。

    共享池耦合在 scratch 里**顺序结算**：后报价的边看到被前面流量
    消耗后的储备。返回 (总输出, 边信息, 节点转换率 ρ, 节点流入)。
    """
    scratch = {e.pool.addr: (e.pool.r0, e.pool.r1)
               for es in out_edges.values() for e in es}
    inflow = {(token_in, 0): float(amount)}
    info, total = {}, 0.0
    for node in topo:
        a = inflow.get(node, 0.0)
        if a <= 0:
            continue
        edges = out_edges.get(node)
        if not edges:
            if node[0] == token_out:
                total += a
            continue
        rs = ratios[node]
        xs = [int(a * r) for r in rs]
        if max(rs) > 0:                 # ★ 只有活跃出边才归位余数（取整丢尾）
            # 全休眠（rs 全 0）时流入"卡住"：不计产出、不向下游传播——消灭
            # "份额 0 却有流量"的余数伪影（PEPE@d1 硬灌 P5 的 bug）。卡住的水
            # 由 _relax_sweeps 的冷唤醒"补全下游路由"来激活（Fix B）。
            xs[max(range(len(rs)), key=lambda j: rs[j])] += int(a) - sum(xs)
        for j, e in enumerate(edges):
            x = xs[j]
            r0, r1 = scratch[e.pool.addr]
            rin, rout = (r0, r1) if e.src == e.pool.t0 else (r1, r0)
            xf = x * e.pool.fee
            out = xf * rout // (rin * FEE_DEN + xf) if x > 0 else 0
            # 顺序结算：更新共享池的 scratch 储备
            if e.src == e.pool.t0:
                scratch[e.pool.addr] = (rin + x, rout - out)
            else:
                scratch[e.pool.addr] = (rout - out, rin + x)
            info[(node, j)] = (x, out, rin, rout)
            nxt = (e.dst, node[1] + 1)
            if e.dst == token_out:
                total += out
            else:
                inflow[nxt] = inflow.get(nxt, 0.0) + out
    # 反向（逆拓扑）计算节点转换率 ρ = 每单位流入最终换出多少 token_out
    rho = {}
    for node in reversed(topo):
        if node[0] == token_out:
            rho[node] = 1.0
            continue
        a = inflow.get(node, 0.0)
        if a <= 0 or node not in out_edges:
            rho[node] = 0.0
            continue
        v = sum(info[(node, j)][1] * rho.get((e.dst, node[1] + 1), 0.0)
                for j, e in enumerate(out_edges[node]))
        rho[node] = v / a
    return total, info, rho, inflow


def _potential_rho(out_edges, topo, token_out: str) -> dict:
    """DAG 内拓扑序 DP：每个节点的"潜在续转"（spot 最优上界，无环不上溢）。

    用途：休眠边唤醒测试（split_allocate）——替代当前 ρ。冷子树节点（无流量）
    当前 ρ=0，导致"不直连目标币"的冷路径永远唤不醒（K3 证实缺陷，实验 +21%）。
    潜在值只负责给资格（上界），护栏（完整重模拟+严格改善）兜真。
    注意：不能在任意图上做 spot 不动点——套利环（spot 乘积>1）会发散成 inf。
    """
    pot = {}
    for node in reversed(topo):
        if node[0] == token_out:
            pot[node] = 1.0
            continue
        edges = out_edges.get(node)
        if not edges:
            pot[node] = 0.0
            continue
        cands = []
        for e in edges:
            rin, rout = ((e.pool.r0, e.pool.r1) if e.src == e.pool.t0
                         else (e.pool.r1, e.pool.r0))
            rate = e.pool.fee / FEE_DEN * rout / rin     # spot 汇率（x→0 最优态）
            cands.append(rate * pot.get((e.dst, node[1] + 1), 0.0))
        pot[node] = max(cands)
    return pot


def _relax_sweeps(out_edges, topo, token_in: str, token_out: str, amount, *,
                  ratios, total, info, rho, pot, delta: float, sweeps: int,
                  min_delta: float, eps: float, cold_mode: bool):
    """成对转移 water-filling 主循环（Phase 1 / Phase 2 共用）。

    每 sweep δ 减半；每分叉口最多 8 次转移；完整重模拟、严格改善才接受。
    活跃边续转恒用当前 ρ；休眠边：cold_mode=False 用当前 ρ（可能=0，旧行为），
    cold_mode=True 用潜在-ρ（spot 上界，K3 冷子树唤醒修复）。

    cold_mode 额外的探索纪律（_potential_rho 剩余问题 ①②）：
    · failed 集：被护栏拒绝的休眠边记入本 sweep 的 failed，不再重复试（省报价）；
      一旦有任何接受（状态变了）则清空——避免过度保守。
    · 候选降序：拒绝后不 break，继续试下一条候选——避免"坏冷边截断好冷边"
      （旧逻辑 break 会让 B 拒绝后 A 永远轮不到，实测 A 份额从 28% 缩到 5.8%）。
    """
    for _ in range(sweeps):
        failed: set = set()
        for node in topo:
            edges = out_edges.get(node)
            if not edges or len(edges) < 2:
                continue
            for _attempt in range(8):               # 每节点每 sweep 最多 8 次转移
                marg = []
                for j, e in enumerate(edges):
                    if (node, j) in info and info[(node, j)][0] > 0:
                        x, _, rin, rout = info[(node, j)]
                        cont = rho.get((e.dst, node[1] + 1), 0.0)
                    else:                            # 休眠边：0+ 瞬时边际（唤醒）
                        x = 0
                        rin, rout = ((e.pool.r0, e.pool.r1) if e.src == e.pool.t0
                                     else (e.pool.r1, e.pool.r0))
                        cont = (pot.get((e.dst, node[1] + 1), 0.0) if cold_mode
                                else rho.get((e.dst, node[1] + 1), 0.0))
                    marg.append(_marginal_cpmm(rin, rout, x, e.pool.fee) * cont)
                rs = ratios[node]
                active = [j for j in range(len(edges)) if rs[j] > 0]
                if not active:
                    break
                worst_j = min(active, key=lambda j: marg[j])
                if cold_mode:
                    # 候选按边际降序，跳过 failed/无效/自己，试多条冷边
                    chosen = None
                    for j in sorted(range(len(edges)), key=lambda j: -marg[j]):
                        if j in failed or marg[j] <= 0 or j == worst_j:
                            continue
                        if marg[j] <= marg[worst_j]:
                            break                   # 等边际（KKT）→ 该节点收敛
                        chosen = j
                        break
                    if chosen is None:
                        break
                    best_j = chosen
                else:
                    best_j = max(range(len(edges)), key=lambda j: marg[j])
                    if best_j == worst_j or marg[best_j] <= marg[worst_j]:
                        break                       # 等边际（KKT）→ 该节点收敛
                d = min(delta, rs[worst_j])
                if d <= 0:
                    break
                trial = {n: list(v) for n, v in ratios.items()}
                trial[node][best_j] += d
                trial[node][worst_j] -= d
                if cold_mode:
                    # ★ Fix B：补全下游路由（根治余数伪影）——反复"模拟+激活"
                    # 把"有流入但出边全休眠"的节点激活（最优潜在边份额置 1），
                    # 让冷边唤醒后的水流能真正到达终点；Fix A 让卡住的水不虚计。
                    for _ in range(len(topo) + 1):
                        t2, info2, rho2, inflow2 = _simulate(out_edges, topo, trial,
                                                             token_in, token_out, amount)
                        act = None
                        for n in reversed(topo):
                            if n[1] == 0 or inflow2.get(n, 0.0) <= 0:
                                continue
                            es = out_edges.get(n)
                            if not es or any(r > 0 for r in trial[n]):
                                continue            # 已有活跃出边 → 交给分叉口
                            cands = []
                            for j, e in enumerate(es):
                                rin, rout = ((e.pool.r0, e.pool.r1) if e.src == e.pool.t0
                                             else (e.pool.r1, e.pool.r0))
                                rate = e.pool.fee / FEE_DEN * rout / rin
                                cands.append(rate * pot.get((e.dst, n[1] + 1), 0.0))
                            if not any(c > 0 for c in cands):
                                continue            # 无潜在续转 → 保持卡住（诚实为 0）
                            act = max(range(len(es)), key=lambda j: cands[j])
                            trial[n][act] = 1.0
                            break
                        if act is None:
                            break
                else:
                    t2, info2, rho2, _ = _simulate(out_edges, topo, trial,
                                                   token_in, token_out, amount)
                if t2 > total + eps:                # ★ 完整重模拟护栏
                    ratios, total, info, rho = trial, t2, info2, rho2
                    if cold_mode:
                        failed.clear()              # 状态变了，重新考虑一切
                    continue
                else:
                    if cold_mode:
                        failed.add(best_j)          # 本 sweep 不再试这条，转下一条候选
                        continue
                    break
        if delta < min_delta:
            break
        delta /= 2.0
    return ratios, total, info, rho


def split_allocate(routes, token_in: str, token_out: str, amount: int, *,
                   sweeps: int = 16, delta0: float = 0.25,
                   min_delta: float = 1 / 4096, eps: float = 1.0):
    """③ 层主入口：Top-N 候选 → DAG → 成对转移 water-filling（两阶段）。

    初始全部流量押最优单路，δ 从 0.25 起每 sweep 减半到编码粒度下限
    （demo 1/4096，链上 u16 ratio 对应 1/65536）。每次转移完整重模拟、
    严格改善才接受 ⇒ 结果单调不劣于初始单路。

    两阶段（K3 冷子树唤醒修复，2026-09-24）：
    · Phase 1（cold_mode=False）：完全旧行为——休眠边续转用当前 ρ。收敛到旧局部最优。
    · Phase 2（cold_mode=True）：从 Phase 1 收敛态出发，休眠边改用 DAG 潜在-ρ
      （`_potential_rho` spot 上界），给"不直连目标币、下游无流量"的冷路径唤醒资格。
    为什么分开：潜在-ρ 混入 Phase 1 会改变贪婪搜索轨迹、可能落入更差的局部最优
    （实测 base 宇宙场景 5 从 3.283B 退化到 3.229B）。Phase 2 从旧收敛态出发、
    只接受严格改善 ⇒ 单调 ≥ 旧行为，不可能退化。
    """
    routes = sorted(routes, key=lambda t: -t[0])
    out_edges, topo = _layered_dag(routes, token_in)
    ratios = {n: [0.0] * len(es) for n, es in out_edges.items()}
    tok, depth = token_in, 0                        # 初始：全押最优单路
    for e in routes[0][1]:
        edges = out_edges[(tok, depth)]
        j = next(i for i, ee in enumerate(edges) if ee.pool.addr == e.pool.addr)
        ratios[(tok, depth)][j] = 1.0
        tok, depth = e.dst, depth + 1
    total, info, rho, inflow = _simulate(out_edges, topo, ratios,
                                         token_in, token_out, amount)
    ratios, total, info, rho = _relax_sweeps(
        out_edges, topo, token_in, token_out, amount, ratios=ratios, total=total,
        info=info, rho=rho, pot={}, delta=delta0, sweeps=sweeps,
        min_delta=min_delta, eps=eps, cold_mode=False)
    pot = _potential_rho(out_edges, topo, token_out)
    ratios, total, info, rho = _relax_sweeps(
        out_edges, topo, token_in, token_out, amount, ratios=ratios, total=total,
        info=info, rho=rho, pot=pot, delta=delta0, sweeps=sweeps,
        min_delta=min_delta, eps=eps, cold_mode=True)
    return total, ratios, info, out_edges


# ----------------------------------------------------------------------------
# Demo 宇宙与场景
# ----------------------------------------------------------------------------
def base_universe() -> list[Pool]:
    """主干深池 + 一个三池 meme（衰减期：三池全部 SHALLOW——v1 里此刻=TAIL，无路由）。"""
    def p(addr, t0, t1, r0, r1, liquid=Liquid.DEEP, trust=Trust.CORE, fee=9970):
        """参数序与 Pool 完全一致——本文件曾因 helper/构造器两种顺序并存踩坑。"""
        return Pool(addr, t0, t1, r0, r1, fee=fee,
                    verdict=Verdict(trust, liquid))

    # 定价基准：WETH=2000 USDC · WBTC=100K USDC · MEME=0.001 USDC · PEPE=2e-6 USDC
    return [
        # 主干（DEEP）
        p("P1", "USDC", "WETH", 100 * Tok.M, 50 * Tok.K),
        p("P2", "USDC", "WBTC", 80 * Tok.M, 800 * SCALE),
        p("P3", "WETH", "WBTC", 10 * Tok.K, 200 * SCALE),
        # 中转浅一些的池（MID）
        p("P4", "WETH", "PEPE", 400 * SCALE, 400 * Tok.B, liquid=Liquid.MID),
        p("P5", "USDC", "PEPE", 300 * Tok.K, 150 * Tok.B, liquid=Liquid.MID),
        # ★ meme 三池，全部 SHALLOW（衰减期）。v1 架构下：三池判 TAIL → 全部
        #   挤出 core_adj，ETH→MEME 主搜索空 + 索引非 Hub 端点 None → 订单丢失。
        #   v2：SHALLOW 只是排序靠后，路由照常找到。
        #   M1：低费直连（0.05%）但浅（4K WETH）；M2/M3：深一点的绕行
        p("M1", "WETH", "MEME", 4 * Tok.K, 8 * Tok.B, liquid=Liquid.SHALLOW, fee=9995),
        p("M2", "USDC", "MEME", 12 * Tok.M, 12 * Tok.B, liquid=Liquid.SHALLOW, fee=9990),
        p("M3", "PEPE", "MEME", 50 * Tok.B, 100 * Tok.M, liquid=Liquid.SHALLOW, fee=9995),
    ]


def demo():
    print("=" * 78)
    print("RoutingGraph v2 —— 可达性与搜索空间分离（核心算法 demo）")
    print("=" * 78)

    # ---- 场景 1：meme 衰减期退出（v1 的致命缺口）----
    g = RoutingGraph(base_universe())
    for amt, label in [(1 * Tok.K, "小单 1K USDC"), (500 * Tok.K, "大单 500K USDC")]:
        routes, stats = search_routes(g, "WETH", "MEME", g_adj_amount(amt))
        print(f"\n[场景1·meme 衰减退出] {label}：WETH -> MEME")
        print(f"  三池全 SHALLOW（v1 此刻=TAIL，订单丢失）→ v2 命中 {len(routes)} 条路由")
        for out, path in routes[:3]:
            print(f"    out={out/SCALE:,.2f} MEME | {fmt_path('WETH', path)}")
        print(f"  quotes={stats['quotes']}（meme 侧度数 3 < fanout_cap=12 → 天然穷举，完备）")

    # ---- 场景 2：金额依赖（同一图，不同金额走不同的路）----
    print("\n[场景2·金额依赖] 金额放大 → 浅池滑点显现，relax 自动换路（无需交叉点分档）")
    for amt in (5 * SCALE, 50 * SCALE, 500 * SCALE):
        routes, _ = search_routes(g, "WETH", "MEME", amt)
        best_out, best_path = routes[0]
        pools_seq = "+".join(e.pool.addr for e in best_path)
        print(f"  in={amt/SCALE:>6,.0f} WETH | best out={best_out/SCALE:>14,.2f} MEME | 经 {pools_seq}")

    # ---- 场景 3：Hub 预算（爆炸点治理）----
    print("\n[场景3·Hub 度数预算] 给 WETH 挂 300 个 SHALLOW alt 池（各再连 PEPE 使其够 transit 资格）")
    pools = base_universe()
    rng = random.Random(7)
    for i in range(300):                                # 模拟 WETH 式高度数
        pools.append(Pool(f"A{i}", "WETH", f"alt{i}",
                          rng.randint(50, 500) * Tok.K, rng.randint(1, 9) * Tok.B,
                          verdict=Verdict(Trust.CORE, Liquid.SHALLOW)))
        pools.append(Pool(f"B{i}", "PEPE", f"alt{i}",
                          rng.randint(1, 5) * Tok.B, rng.randint(1, 9) * Tok.B,
                          verdict=Verdict(Trust.CORE, Liquid.SHALLOW)))
    g_big = RoutingGraph(pools)
    print(f"  WETH 度数 = {len(g_big.adj['WETH'])}")
    for cap, label in [(10**9, "无预算（穷举）"), (12, "fanout_cap=12（预算）")]:
        t0 = time.perf_counter()
        routes, stats = search_routes(g_big, "WETH", "USDC", 10 * Tok.K, fanout_cap=cap)
        dt = (time.perf_counter() - t0) * 1000
        capped = stats["fanout_capped"]
        print(f"  {label:<22} | {dt:7.1f} ms | quotes={stats['quotes']:>6} | "
              f"best out={routes[0][0]/SCALE:,.4f} | 被截断节点={len(capped)}")

    # ---- 场景 4：trust 硬闸（BLOCKED 是唯一整池消失的理由）----
    print("\n[场景4·毒池硬闸] MEME/USDC 池标记 BLOCKED → 整池从图中消失")
    pools = base_universe()
    pools.append(Pool("SCAM", "MEME", "USDC", 500 * Tok.M, 2 * Tok.M, fee=9500,
                      verdict=Verdict(Trust.BLOCKED, Liquid.DEEP)))
    g2 = RoutingGraph(pools)
    routes, _ = search_routes(g2, "WETH", "MEME", 1 * Tok.K)
    used = {e.pool.addr for _, p_ in routes for e in p_}
    print(f"  命中 {len(routes)} 条路由；SCAM 池出现 = {'SCAM' in used}（应为 False）")
    for out, path in routes[:2]:
        print(f"    out={out/SCALE:,.2f} MEME | {fmt_path('WETH', path)}")

    # ---- 场景 5：拆单（③ 层：分层 DAG + 成对转移 water-filling）----
    print("\n[场景5·拆单] WETH -> MEME 大单 2000 WETH：最优单路 vs DAG 拆分")
    X = 2000 * SCALE
    routes, _ = search_routes(g, "WETH", "MEME", X)
    single_out, single_path = routes[0]
    total, ratios, info, out_edges = split_allocate(routes, "WETH", "MEME", X)
    print(f"  最优单路: out={single_out/SCALE:>14,.0f} MEME | "
          f"{'+'.join(e.pool.addr for e in single_path)}")
    print(f"  DAG 拆分: out={total/SCALE:>14,.0f} MEME | "
          f"提升 {(total/single_out-1)*100:+.2f}%（重模拟护栏保证 ≥ 单路）")
    for node in sorted(out_edges):
        edges = out_edges[node]
        active = [(r, e) for r, e in zip(ratios[node], edges) if r > 0.005]
        if len(active) >= 2:
            print(f"  分叉点 {node[0]}@d{node[1]}: "
                  + " | ".join(f"{e.pool.addr}→{e.dst} {r:.1%}" for r, e in active))

    # ---- 场景 6：冷子树唤醒（K3 缺陷修复的验证）----
    # 冷路径 P4→PEPE→M3 切片边际 2.3M > 直连 M1 的 2.0M，但 PEPE@d1 无流量
    # → 旧实现（休眠边续转用当前 ρ=0）永远唤醒不了 P4；修复版用 DAG 潜在-ρ
    print("\n[场景6·冷子树唤醒修复] 冷路径（不直连目标币、下游无流量）切片边际更高")
    V6 = lambda a, t0, t1, r0, r1, fee=9970, liq=Liquid.DEEP: Pool(
        a, t0, t1, r0, r1, fee=fee, verdict=Verdict(Trust.CORE, liq))
    pools6 = [
        V6("P1", "USDC", "WETH", 100 * Tok.M, 50 * Tok.K),
        V6("M2", "USDC", "MEME", 12 * Tok.M, 12 * Tok.B, fee=9990, liq=Liquid.SHALLOW),
        V6("M1", "WETH", "MEME", 4 * Tok.K, 8 * Tok.B, fee=9995, liq=Liquid.SHALLOW),
        V6("P4", "WETH", "PEPE", 5 * Tok.K, 115 * Tok.B, liq=Liquid.MID),
        V6("M3", "PEPE", "MEME", 100 * Tok.B, 10 * Tok.B, fee=9995, liq=Liquid.SHALLOW),
    ]
    g6 = RoutingGraph(pools6)
    X6 = 2000 * SCALE
    routes6, _ = search_routes(g6, "WETH", "MEME", X6)
    single6 = routes6[0][0]
    total6, ratios6, _, oe6 = split_allocate(routes6, "WETH", "MEME", X6)
    p4 = sum(ratios6[("WETH", 0)][j]
             for j, e in enumerate(oe6[("WETH", 0)]) if e.pool.addr == "P4")
    print(f"  单路 best = {single6/SCALE:,.0f} MEME → 拆分 = {total6/SCALE:,.0f}"
          f"（{(total6/single6-1)*100:+.1f}%）")
    for node in sorted(oe6):
        active = [(rr, e) for rr, e in zip(ratios6[node], oe6[node]) if rr > 0.005]
        if active:
            print(f"  分叉点 {node[0]}@d{node[1]}: "
                  + " | ".join(f"{e.pool.addr}→{e.dst} {rr:.1%}" for rr, e in active))
    print(f"  冷路径 P4 份额 = {p4:.1%}（修复前恒 0%——K3 实验证实的缺陷）")

    # ---- 场景 7：多冷边竞争（failed 集 + 候选降序，_potential_rho 剩余问题 ①②）----
    # 坏冷边 B 估计更高（3M > 2.3M）先被试；旧 break 逻辑会让好冷边 A 等 B 塌陷
    # 才轮到（A 份额缩到 5.8%）；修复后 B 被拒即记 failed、继续试 A → A 拿 28.1%
    print("\n[场景7·多冷边竞争] 坏冷边先被试不再截断好冷边（failed 集 + 候选降序）")
    pools7 = [
        V6("P1", "USDC", "WETH", 100 * Tok.M, 50 * Tok.K),
        V6("M2", "USDC", "MEME", 12 * Tok.M, 12 * Tok.B, fee=9990, liq=Liquid.SHALLOW),
        V6("M1", "WETH", "MEME", 4 * Tok.K, 8 * Tok.B, fee=9995, liq=Liquid.SHALLOW),
        V6("P4", "WETH", "PEPE", 5 * Tok.K, 115 * Tok.B, liq=Liquid.MID),   # A·好冷边
        V6("M3", "PEPE", "MEME", 100 * Tok.B, 10 * Tok.B, fee=9995, liq=Liquid.SHALLOW),
        V6("P8", "WETH", "SOL", 200 * SCALE, 20 * Tok.B, liq=Liquid.MID),   # B·坏冷边（spot 高但一浇就塌）
        V6("M9", "SOL", "MEME", 1 * Tok.B, 30 * Tok.M, fee=9995, liq=Liquid.SHALLOW),
    ]
    g7 = RoutingGraph(pools7)
    routes7, _ = search_routes(g7, "WETH", "MEME", X6)
    single7 = routes7[0][0]
    total7, ratios7, _, oe7 = split_allocate(routes7, "WETH", "MEME", X6)
    w0_7 = oe7[("WETH", 0)]
    p4_7 = sum(ratios7[("WETH", 0)][j] for j, e in enumerate(w0_7) if e.pool.addr == "P4")
    print(f"  单路 best = {single7/SCALE:,.0f} → 拆分 = {total7/SCALE:,.0f}"
          f"（{(total7/single7-1)*100:+.1f}%）")
    print(f"  好冷边 P4 份额 = {p4_7:.1%}（旧 break 逻辑只有 5.8%——被坏冷边延误截断）")


def g_adj_amount(x: int) -> int:
    """场景1 辅助：USDC 计价金额转 WETH 输入（走 P1 汇率）。占位简化。"""
    p = Pool("P1", "USDC", "WETH", 100 * Tok.M, 50 * Tok.K)
    return p.out("USDC", x)


if __name__ == "__main__":
    demo()
