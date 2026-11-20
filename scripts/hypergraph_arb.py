#!/usr/bin/env python3
"""
hypergraph_arb.py — 多协议套利超图构建与路径发现 + ASGM 凸优化求解器

演示：超图数据结构、6 种协议边类型、路径构建、路径搜索、利润计算、
      ASGM 两层优化（路径级 + 跳内平行边）、收敛性分析。

ASGM 实现依据：PRIME 论文 Algorithm 3（2603.08337v2）
  - 外层：路径级权重分配，每步找最低/最高边际价格路径，Armijo 回溯线搜索
  - 内层：跳内平行边权重分配，等边际价格收敛
  - 免学习率设计：自适应步长 + 指数衰减，对抗 $10^{11}$ 数值尺度差
  - 线性收敛率：每步改进与当前最优性差距成正比（Pairwise Frank-Wolfe 更新）

运行：python scripts/hypergraph_arb.py
"""

from dataclasses import dataclass, field
from typing import Optional, Callable
from collections import Counter
import math


# ═══════════════════════════════════════════════
# 一、超图核心数据结构
# H(V, E, F, C) — 节点、边、函数、约束
# ═══════════════════════════════════════════════

@dataclass
class Node:
    """超图节点：可以是代币，也可以是仓位状态"""
    node_id: str
    node_type: str  # 'token' | 'position'

    def __repr__(self):
        return self.node_id


@dataclass
class Edge:
    """超图边基类。每条边有：函数形式 f(x)、约束 g(x)≤0、状态变化"""
    source: Node
    target: Node
    edge_type: str  # 'swap' | 'borrow' | 'repay' | 'perp_open' | 'perp_close' | 'bridge' | 'flash' | 'flash_repay' | 'release'
    name: str

    def f(self, x: float) -> float:
        """函数形式：输入 → 输出"""
        raise NotImplementedError

    def marginal_price(self, x: float) -> float:
        """边际价格 f'(x)：线性边的导数为常数 f(1)。
        非线性边（如 SwapEdge）必须重写此方法。"""
        return self.f(1.0)  # 线性边：f(x) = kx → f'(x) = k = f(1)

    def g(self, x: float) -> float:
        """约束：g(x) ≤ 0 表示满足约束。默认无约束"""
        return -1.0  # 默认满足

    def __repr__(self):
        return f"[{self.edge_type:12s}] {self.source} → {self.target}"


# === 6 种协议边类型 ===

class SwapEdge(Edge):
    """DEX Swap 边：凹函数 f(x) = R_out * x / (R_in + x)

    这是超图中**唯一非线性的边类型**，是所有套利利润的根源。
    """
    def __init__(self, source: Node, target: Node,
                 R_in: float, R_out: float, name: str = ""):
        super().__init__(source, target, 'swap',
                         name or f"swap({source}→{target})")
        self.R_in = R_in
        self.R_out = R_out
        self.k = R_in * R_out  # CPMM 常数

    def f(self, x: float) -> float:
        """CPMM: 输出 = R_out * x / (R_in + x)，严格凹"""
        return self.R_out * x / (self.R_in + x)

    def marginal_price(self, x: float) -> float:
        """边际价格 f'(x) = R_out * R_in / (R_in + x)²，随 x 递减"""
        return self.R_out * self.R_in / (self.R_in + x) ** 2

    def g(self, x: float) -> float:
        """CPMM 约束：(R_in + x) * (R_out - f(x)) ≥ R_in * R_out"""
        y = self.f(x)
        return -(self.R_in + x) * (self.R_out - y) + self.k


class BorrowEdge(Edge):
    """借贷借出边：线性 f(x) = x，带 LTV 约束

    输入抵押品，输出借出资产。线性，但受 LTV 限制。
    """
    def __init__(self, source: Node, target: Node,
                 ltv: float = 0.8, name: str = ""):
        super().__init__(source, target, 'borrow',
                         name or f"borrow({source}→{target})")
        self.ltv = ltv

    def f(self, x: float) -> float:
        return x

    def g(self, x: float) -> float:
        """LTV 约束：借出量 ≤ 抵押品价值 × LTV"""
        return x * (1 - self.ltv)  # 假设 1:1 计价


class RepayEdge(Edge):
    """借贷还入边：线性 f(x) = x / (1 + r)

    输入借出资产 + 利息，输出释放的抵押品。
    """
    def __init__(self, source: Node, target: Node,
                 interest_rate: float = 0.01, name: str = ""):
        super().__init__(source, target, 'repay',
                         name or f"repay({source}→{target})")
        self.interest_rate = interest_rate

    def f(self, x: float) -> float:
        """扣除利息后释放的抵押品"""
        return x / (1 + self.interest_rate)


class PerpOpenEdge(Edge):
    """永续开仓边：线性 f(x) = x * leverage

    输入保证金，输出名义价值仓位。线性，但需维持保证金率。
    """
    def __init__(self, source: Node, target: Node,
                 leverage: float = 3.0, name: str = ""):
        super().__init__(source, target, 'perp_open',
                         name or f"perp_open({source}→{target})")
        self.leverage = leverage

    def f(self, x: float) -> float:
        return x * self.leverage


class PerpCloseEdge(Edge):
    """永续平仓边：线性，依赖外生价格

    f(x) = x * (1 + (P_open - P_current) / P_open)
    """
    def __init__(self, source: Node, target: Node,
                 P_open: float, P_current: float, name: str = ""):
        super().__init__(source, target, 'perp_close',
                         name or f"perp_close({source}→{target})")
        self.P_open = P_open
        self.P_current = P_current

    def f(self, x: float) -> float:
        return x * (1 + (self.P_open - self.P_current) / self.P_open)


class BridgeEdge(Edge):
    """跨链桥边：线性 f(x) = x * (1 - fee)，带延迟约束

    注意：f(x) 是链上可计算的，但延迟是执行时的约束。
    """
    def __init__(self, source: Node, target: Node,
                 fee: float = 0.001, delay: float = 10.0, name: str = ""):
        super().__init__(source, target, 'bridge',
                         name or f"bridge({source}→{target})")
        self.fee = fee
        self.delay = delay

    def f(self, x: float) -> float:
        return x * (1 - self.fee)

    def g(self, x: float) -> float:
        """延迟约束：价差窗口需 ≥ 延迟"""
        return self.delay - 30.0  # 假设价差窗口 30 秒


class FlashLoanEdge(Edge):
    """闪电贷借出边：线性 f(x) = x，零成本零滑点

    但必须在同一原子交易内还回，否则整笔交易 revert。
    """
    def __init__(self, source: Node, target: Node, name: str = ""):
        super().__init__(source, target, 'flash',
                         name or f"flash({source}→{target})")

    def f(self, x: float) -> float:
        return x

    def g(self, x: float) -> float:
        """闪电贷约束：最终余额必须 ≥ 借入量"""
        return 0.0  # 运行时验证


class FlashRepayEdge(Edge):
    """闪电贷还回边：f(x) = x * (1 + interest)"""
    def __init__(self, source: Node, target: Node,
                 interest: float = 0.000, name: str = ""):
        super().__init__(source, target, 'flash_repay',
                         name or f"flash_repay({source}→{target})")
        self.interest = interest

    def f(self, x: float) -> float:
        return x * (1 + self.interest)


class ReleaseEdge(Edge):
    """抵押品释放边：Aave 还入后，抵押品解锁

    f(x) = x，线性，1:1 释放
    """
    def __init__(self, source: Node, target: Node, name: str = ""):
        super().__init__(source, target, 'release',
                         name or f"release({source}→{target})")

    def f(self, x: float) -> float:
        return x


# ═══════════════════════════════════════════════
# 二、超图引擎
# ═══════════════════════════════════════════════

class Hypergraph:
    """多协议套利超图 H(V, E, F, C)

    提供：节点/边管理、路径搜索、利润计算、可视化。
    """

    def __init__(self, name: str = "arb_hypergraph"):
        self.name = name
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []
        self.adjacency: dict[str, list[Edge]] = {}

    def add_node(self, node_id: str, node_type: str = 'token') -> Node:
        if node_id not in self.nodes:
            self.nodes[node_id] = Node(node_id, node_type)
            self.adjacency[node_id] = []
        return self.nodes[node_id]

    def add_edge(self, edge: Edge):
        self.edges.append(edge)
        self.adjacency[edge.source.node_id].append(edge)

    def get_outgoing(self, node_id: str) -> list[Edge]:
        return self.adjacency.get(node_id, [])

    def get_node(self, node_id: str) -> Optional[Node]:
        return self.nodes.get(node_id)

    # ─── 路径搜索 ───

    def find_paths(self, start: str, end: str,
                   max_hops: int = 6) -> list[list[Edge]]:
        """DFS 搜索所有路径（小图演示用，不剪枝）

        循环路径（start == end）：
          - 用边去重（edge_id）防止无限循环
          - 允许重复访问节点（如 USDC 在闪电贷→swap→还回中会出现两次）
          - 不重复使用同一条边
        """
        paths = []
        is_cycle = (start == end)

        def dfs(current: str, target: str,
                path: list[Edge], used_edges: set):
            if len(path) > max_hops:
                return
            if current == target and len(path) > 0:
                paths.append(path.copy())
                # 不 return：继续搜索更长路径（如 flash→swap→swap→swap→flash_repay）
            for edge in self.get_outgoing(current):
                eid = id(edge)
                if eid in used_edges:
                    continue
                nxt = edge.target.node_id
                if is_cycle and nxt == start:
                    if len(path) > 0:
                        new_path = path + [edge]
                        if len(new_path) <= max_hops:
                            paths.append(new_path)
                    continue  # 回到起点是一条路径，但不继续往下走（回到起点就没法再走了）
                used_edges.add(eid)
                path.append(edge)
                dfs(nxt, target, path, used_edges)
                path.pop()
                used_edges.remove(eid)

        if is_cycle:
            dfs(start, end, [], set())
        else:
            dfs(start, end, [], set())
        return paths

    # ─── 路径执行 ───

    def path_profit(self, path: list[Edge], input_amount: float) -> float:
        """执行路径并返回最终输出量"""
        amount = input_amount
        for edge in path:
            amount = edge.f(amount)
        return amount - input_amount

    def print_path(self, path: list[Edge], input_amount: float = 1.0):
        """打印路径详情，逐跳显示输入→输出"""
        print(f"  路径 ({len(path)} 跳):")
        amount = input_amount
        for i, edge in enumerate(path):
            next_amount = edge.f(amount)
            print(f"    {i+1}. {edge}")
            print(f"       {amount:>12.4f}  →  {next_amount:.4f}")
            amount = next_amount
        profit = amount - input_amount
        print(f"  ───────────────────────────────────")
        print(f"  最终输出: {amount:>12.6f}")
        print(f"  利润:     {profit:>12.6f}  ({profit/input_amount*100:+.4f}%)")
        return amount

    # ─── 可视化 ───

    def summary(self):
        """打印超图概况"""
        print(f"╔═══ 超图: {self.name} ═══╗")
        print(f"  节点数: {len(self.nodes)}")
        for n_id, n in self.nodes.items():
            marker = "●" if n.node_type == 'token' else "◆"
            print(f"    {marker} [{n.node_type:8s}] {n_id}")
        print(f"  边数: {len(self.edges)}")
        type_counts = Counter(e.edge_type for e in self.edges)
        for t, c in type_counts.most_common():
            print(f"    [{t:12s}] {c} 条")
        print(f"╚{'═' * 40}╝")

    def draw_ascii(self, highlight_path: Optional[list[Edge]] = None):
        """纯文本画布绘制超图结构"""
        highlight_ids = set()
        if highlight_path:
            for e in highlight_path:
                highlight_ids.add(e.source.node_id)
                highlight_ids.add(e.target.node_id)

        print(f"\n  {self.name}")
        print(f"  {'─' * len(self.name)}")

        # 分组：代币节点和仓位节点
        token_nodes = [n for n in self.nodes.values() if n.node_type == 'token']
        pos_nodes = [n for n in self.nodes.values() if n.node_type == 'position']

        if token_nodes:
            print("  [代币节点]")
            for n in token_nodes:
                hl = " ◀" if n.node_id in highlight_ids else ""
                print(f"    ● {n.node_id}{hl}")

        if pos_nodes:
            print("  [仓位状态]")
            for n in pos_nodes:
                hl = " ◀" if n.node_id in highlight_ids else ""
                print(f"    ◆ {n.node_id}{hl}")

        print("  [边]")
        for e in self.edges:
            hl = " ◀◀" if highlight_path and e in highlight_path else ""
            print(f"    {e}{hl}")


# ═══════════════════════════════════════════════
# 三、ASGM 凸优化求解器
# 实现了 PRIME 论文 Algorithm 3 的两层结构：
#   外层 — 路径级权重分配（跨路径）
#   内层 — 跳内平行边权重分配（hop 级）
# ═══════════════════════════════════════════════

# ─── 路径函数工具 ───

def path_output(path: list[Edge], x: float) -> float:
    """f_p(x) = 路径复合函数：逐边执行，后边的输入 = 前边的输出"""
    amount = x
    for edge in path:
        amount = edge.f(amount)
    return amount


def path_marginal_price(path: list[Edge], x: float) -> float:
    """f_p'(x) = 路径边际价格（链式法则）

    对路径 f_p = f_k ∘ ... ∘ f_1，链式法则：
    f_p'(x) = f_k'(f_{k-1}(...f_1(x))) · ... · f_2'(f_1(x)) · f_1'(x)

    所有边类型中只有 SwapEdge 是非线性的（f'(x) 随 x 递减）；
    线性边（借贷/永续/桥/闪电贷）的 f'(x) = 常数 = f(1.0)。
    """
    grad = 1.0
    amount = x
    for edge in path:
        grad *= edge.marginal_price(amount)
        amount = edge.f(amount)
    return grad


# ─── 跳内平行边优化（内层 ASGM） ───

def optimize_hop_weights(edges: list[Edge], x: float,
                         alpha: float = 0.1, beta: float = 0.5,
                         max_iter: int = 500, tol: float = 1e-10,
                         delta0: float = 0.1,
                         verbose: bool = False) -> tuple[list[float], dict]:
    """内层 ASGM：一条 hop 内平行边的权重分配

    问题：给定 hop 内平行边集 E = {e_1, ..., e_m}，输入 x，
    max sum_e f_e(w_e · x)  s.t. sum(w_e)=1, w_e >= 0

    最优条件：所有平行边的边际价格相等。
    当所有边都是线性时，任意分配等价（边际价格常数）；
    只有包含 SwapEdge（凹函数）时才有优化意义。

    Args:
        edges: hop 内的平行边列表
        x: 当前 hop 的总输入量
        alpha/beta/max_iter/tol/delta0: ASGM 参数

    Returns:
        weights: 最优边权重 [w_0, ..., w_{m-1}]
        info: 诊断信息
    """
    m = len(edges)
    if m <= 1:
        return [1.0] * m, {
            "iterations": 0, "converged": True,
            "output": edges[0].f(x), "marginal_prices": [edges[0].marginal_price(x)]}

    w = [1.0 / m] * m
    t = 0
    info = {"iterations": 0, "converged": False, "J_history": []}

    if verbose:
        print(f"    内层 ASGM: {m} 条平行边, x = {x:.2f}")
        print(f"    ├─ α={alpha}, β={beta}, max_iter={max_iter}, tol={tol}")
        for i, e in enumerate(edges):
            mp = e.marginal_price(x / m)
            print(f"    ├─ 边 {i}: {e.edge_type} 初始 mp={mp:.6f}")

    for t in range(max_iter):
        # 计算每条边的输出和边际价格
        outputs = []
        g = []
        for i, edge in enumerate(edges):
            inp = w[i] * x
            outputs.append(edge.f(inp))
            g.append(edge.marginal_price(inp))

        J_curr = sum(outputs)
        info["J_history"].append(J_curr)

        # 找最低/最高边际价格的边
        i_min = min(range(m), key=lambda i: g[i])
        i_max = max(range(m), key=lambda i: g[i])

        # 收敛检查：所有边际价格相等
        if g[i_max] - g[i_min] < tol * max(1.0, abs(g[i_max])):
            info["converged"] = True
            break

        # Armijo 回溯线搜索
        # SIGN = [+1, -1]: i_max 加分配（最高效）, i_min 减分配（最低效）
        Delta = delta0
        max_delta = min(w[i_min], 1.0 - w[i_max])  # 从 i_min 最多减 w[i_min], 给 i_max 最多到 1.0
        if max_delta < 1e-15:
            info["converged"] = True
            break
        Delta = min(Delta, max_delta)

        while True:
            w_new = w.copy()
            w_new[i_max] += Delta  # 最高边际价格 ← 加分配
            w_new[i_min] -= Delta  # 最低边际价格 ← 减分配

            J_new = sum(edges[i].f(w_new[i] * x) for i in range(m))

            # Armijo 条件：实际改进 >= α * 线性近似预测
            expected = alpha * Delta * x * (g[i_max] - g[i_min])
            if J_new >= J_curr + expected or Delta < 1e-16:
                break
            Delta *= beta

        if Delta < 1e-16:
            info["converged"] = True
            break

        w[i_max] += Delta
        w[i_min] -= Delta

    info["iterations"] = t + 1
    final_output = sum(edges[i].f(w[i] * x) for i in range(m))
    info["output"] = final_output
    info["marginal_prices"] = [edges[i].marginal_price(w[i] * x) for i in range(m)]
    info["J"] = final_output

    return w, info


# ─── 路径级优化（外层 ASGM） ───

def asgm_optimize(paths: list[list[Edge]], x: float,
                  alpha: float = 0.1, beta: float = 0.5,
                  max_iter: int = 1000, tol: float = 1e-8,
                  delta0: float = 0.1,
                  verbose: bool = False) -> tuple[list[float], dict]:
    """ASGM 主算法：路径级权重分配（外层）

    问题：给定路径集 P = {p_1, ..., p_n}，总输入 x，
    max J(W) = sum_p f_p(W_p · x)  s.t. sum(W_p)=1, W_p >= 0

    最优条件：所有路径的边际价格相等（引理 1）。
    算法：每步识别最低效路径（p-, 最低边际价格）和最高效路径（p+, 最高边际价格），
    从 p+ 挪流到 p-，步长由 Armijo 回溯线搜索确定。

    Args:
        paths: 路径列表，每条路径是 Edge 列表
        x: 总输入量
        alpha: Armijo 条件参数（默认 1e-4，论文建议）
        beta: 步长衰减因子（默认 0.5，论文建议）
        max_iter: 最大迭代次数
        tol: 收敛阈值（边际价格相对差）
        delta0: 初始步长
        verbose: 是否打印每步诊断

    Returns:
        weights: 最优路径权重 [W_0, ..., W_{n-1}]
        info: 诊断信息（迭代次数、收敛状态、目标值、边际价格）
    """
    n = len(paths)
    if n == 0:
        return [], {"iterations": 0, "converged": True, "J": 0.0}
    if n == 1:
        return [1.0], {"iterations": 0, "converged": True,
                       "J": path_output(paths[0], x)}

    # 初始化：均匀分配
    W = [1.0 / n] * n
    t = 0
    info = {"iterations": 0, "converged": False, "J_history": [],
            "g_history": [], "W_history": []}

    if verbose:
        print(f"\n  ASGM 优化开始: {n} 条路径, x = {x:,.2f}")
        print(f"  ├─ α={alpha}, β={beta}, max_iter={max_iter}, tol={tol}")
        print(f"  └─ 初始权重: {[f'{w:.4f}' for w in W]}")

    for t in range(max_iter):
        # Step 4-6: 计算每条路径的输出和边际价格
        g = []
        outputs = []
        for i, path in enumerate(paths):
            inp = W[i] * x
            outputs.append(path_output(path, inp))
            g.append(path_marginal_price(path, inp))

        J_curr = sum(outputs)
        info["J_history"].append(J_curr)
        info["g_history"].append(g.copy())
        info["W_history"].append(W.copy())

        # Step 7: 识别最低/最高边际价格路径
        p_min = min(range(n), key=lambda i: g[i])
        p_max = max(range(n), key=lambda i: g[i])

        # 收敛检查：边际价格相对差 < tol
        price_diff = g[p_max] - g[p_min]
        if price_diff < tol * max(1.0, abs(g[p_max])):
            info["converged"] = True
            if verbose:
                print(f"  ✓ 收敛 at 迭代 {t+1}: 边际价格差 = {price_diff:.2e}")
            break

        # Step 8: 构建方向向量 SIGN = [0, ..., -1, ..., +1, ..., 0]
        # p_max 加分配 (+1), p_min 减分配 (-1)
        # 把资金从低效路径(p_min)挪到高效路径(p_max)
        # Step 9-12: Armijo 回溯线搜索
        Delta = delta0

        # 保证可行性：W[p_min] - Delta >= 0, W[p_max] + Delta <= 1
        max_feasible = min(W[p_min], 1.0 - W[p_max])
        if max_feasible < 1e-15:
            info["converged"] = True
            if verbose:
                print(f"  ✓ 边界收敛 at 迭代 {t+1}: 无法继续挪流 (max_delta={max_feasible:.2e})")
            break
        Delta = min(Delta, max_feasible)

        armijo_steps = 0
        while True:
            armijo_steps += 1
            # 尝试新权重：p_max 加分配（高效路径）, p_min 减分配（低效路径）
            W_new = W.copy()
            W_new[p_max] += Delta
            W_new[p_min] -= Delta

            # 计算新目标
            J_new = sum(path_output(paths[i], W_new[i] * x) for i in range(n))

            # Armijo 条件：J_new >= J_curr + α·Δ·x·(g_p+ - g_p-)
            expected = alpha * Delta * x * price_diff
            if J_new >= J_curr + expected or Delta < 1e-16:
                break
            Delta *= beta

        if Delta < 1e-16:
            info["converged"] = True
            if verbose:
                print(f"  ✓ 步长耗尽 at 迭代 {t+1}")
            break

        # Step 13-14: 更新权重
        W[p_max] += Delta
        W[p_min] -= Delta

        if verbose and (t + 1) % 10 == 0:
            print(f"  iter {t+1:4d}: J={J_curr:.6f}, "
                  f"Δg={price_diff:.2e}, Δ={Delta:.2e}, "
                  f"p+={p_max}(g={g[p_max]:.6f}), p-={p_min}(g={g[p_min]:.6f})")

    info["iterations"] = t + 1
    info["J"] = sum(path_output(paths[i], W[i] * x) for i in range(n))
    info["marginal_prices"] = [path_marginal_price(paths[i], W[i] * x)
                                for i in range(n)]
    info["final_weights"] = W

    if verbose:
        print(f"  ── 完成 ──")
        print(f"  迭代次数: {info['iterations']}")
        print(f"  收敛: {info['converged']}")
        print(f"  最终 J = {info['J']:.6f}")
        print(f"  最终权重: {[f'{w:.6f}' for w in W]}")
        print(f"  边际价格: {[f'{g:.6f}' for g in info['marginal_prices']]}")

    return W, info


# ─── 多重边路径（多 hop，每 hop 有平行边） ───

def multi_hop_path_output(hops: list[list[Edge]], x: float,
                          hop_weights: list[list[float]]) -> float:
    """多重边路径的复合函数：逐 hop 执行，每 hop 内按权重分配

    每 hop 输出 = sum_{e∈E_i} f_e(w_e · input)
    下一 hop 输入 = 上一 hop 输出
    """
    amount = x
    for i, edges in enumerate(hops):
        hop_output = sum(edges[j].f(hop_weights[i][j] * amount)
                         for j in range(len(edges)))
        amount = hop_output
    return amount


def multi_hop_path_marginal_price(hops: list[list[Edge]], x: float,
                                  hop_weights: list[list[float]]) -> float:
    """多重边路径的边际价格（链式法则）

    每 hop 的边际价格 = sum_e f_e'(w_e · input) · w_e
    """
    grad = 1.0
    amount = x
    for i, edges in enumerate(hops):
        hop_grad = sum(edges[j].marginal_price(hop_weights[i][j] * amount)
                       * hop_weights[i][j]
                       for j in range(len(edges)))
        grad *= hop_grad
        amount = sum(edges[j].f(hop_weights[i][j] * amount)
                     for j in range(len(edges)))
    return grad


def asgm_optimize_multi_hop(paths: list[list[list[Edge]]], x: float,
                            alpha: float = 1e-4, beta: float = 0.5,
                            max_iter: int = 500, tol: float = 1e-8,
                            delta0: float = 0.5,
                            verbose: bool = False) -> tuple[list[float], list[list[list[float]]], dict]:
    """两层 ASGM：路径级 + 跳内平行边

    对每条路径，先优化跳内平行边权重（内层 ASGM），
    再优化路径间权重（外层 ASGM）。

    Args:
        paths: 多重边路径列表，每条路径 = [hop_1, hop_2, ...]
               每 hop = [edge_1, ..., edge_m]
        x: 总输入量

    Returns:
        path_weights: 最优路径权重 [W_0, ..., W_{n-1}]
        hop_weights: 每路径每 hop 的边权重
        info: 诊断信息
    """
    n = len(paths)
    if n == 0:
        return [], [], {"iterations": 0, "converged": True, "J": 0.0}

    # 初始化 hop 权重：均匀分配
    hop_weights = []
    for path in paths:
        path_hw = []
        for edges in path:
            m = len(edges)
            path_hw.append([1.0 / m] * m)
        hop_weights.append(path_hw)

    # 外层 ASGM 的路径函数（包装器，每次评估时先用当前 hop 权重）
    def path_fn(path_idx: int, inp: float) -> float:
        return multi_hop_path_output(paths[path_idx], inp, hop_weights[path_idx])

    def path_mp(path_idx: int, inp: float) -> float:
        return multi_hop_path_marginal_price(paths[path_idx], inp, hop_weights[path_idx])

    # 外层 ASGM 迭代
    W = [1.0 / n] * n
    t = 0
    info = {"iterations": 0, "converged": False, "J_history": []}

    if verbose:
        print(f"\n  两层 ASGM 优化开始: {n} 条路径, x = {x:,.2f}")

    for t in range(max_iter):
        # 内层：优化每条路径的 hop 内平行边权重
        for pi in range(n):
            path = paths[pi]
            inp = W[pi] * x
            # 依次优化每个 hop
            amount = inp
            for hi, edges in enumerate(path):
                if len(edges) > 1:
                    w_opt, _ = optimize_hop_weights(edges, amount,
                                                     alpha, beta, 200, 1e-10)
                    hop_weights[pi][hi] = w_opt
                hop_out = multi_hop_path_output(
                    [edges], amount, [hop_weights[pi][hi]])
                amount = hop_out

        # 外层：计算边际价格，识别 p+/p-
        g = []
        outputs = []
        for pi in range(n):
            inp = W[pi] * x
            outputs.append(path_fn(pi, inp))
            g.append(path_mp(pi, inp))

        J_curr = sum(outputs)
        info["J_history"].append(J_curr)

        p_min = min(range(n), key=lambda i: g[i])
        p_max = max(range(n), key=lambda i: g[i])

        price_diff = g[p_max] - g[p_min]
        if price_diff < tol * max(1.0, abs(g[p_max])):
            info["converged"] = True
            break

        # Armijo 回溯
        Delta = delta0
        max_feasible = min(W[p_max], 1.0 - W[p_min])
        if max_feasible < 1e-15:
            info["converged"] = True
            break
        Delta = min(Delta, max_feasible)

        while True:
            W_new = W.copy()
            W_new[p_max] -= Delta
            W_new[p_min] += Delta

            J_new = sum(path_fn(pi, W_new[pi] * x) for pi in range(n))
            expected = alpha * Delta * x * price_diff
            if J_new >= J_curr + expected or Delta < 1e-16:
                break
            Delta *= beta

        if Delta < 1e-16:
            info["converged"] = True
            break

        W[p_max] -= Delta
        W[p_min] += Delta

    info["iterations"] = t + 1
    info["J"] = sum(path_fn(pi, W[pi] * x) for pi in range(n))
    info["final_weights"] = W

    if verbose:
        print(f"  ── 完成 ──")
        print(f"  迭代次数: {info['iterations']}, 收敛: {info['converged']}")
        print(f"  最终 J = {info['J']:.6f}")

    return W, hop_weights, info


# ═══════════════════════════════════════════════
# 四、示例超图构建
# ═══════════════════════════════════════════════

def build_example_1() -> Hypergraph:
    """
    例 1: 闪电贷 + DEX 循环套利

    超图结构:
        FlashLoan_State
           │ [flash_borrow]        [flash_repay] ↑
           ▼                                        │
        USDC ──[swap R_in=1M]──→ ETH ──[swap]──→ WBTC
           ↑                              │
           └──────[swap R_out=30K]─────────┘

    路径：FlashLoan_State → USDC → ETH → WBTC → USDC → FlashLoan_State
    """
    H = Hypergraph("闪电贷 + DEX 循环套利")

    # 代币节点
    usdc = H.add_node("USDC")
    eth = H.add_node("ETH")
    wbtc = H.add_node("WBTC")

    # 仓位节点
    flash_state = H.add_node("FlashLoan_State", "position")

    # 边 — 注意方向：闪电贷从状态节点借出，还回时回收
    H.add_edge(FlashLoanEdge(flash_state, usdc, name="Aave_FlashLoan_USDC"))
    H.add_edge(SwapEdge(usdc, eth, R_in=1_000_000, R_out=500,
                        name="UniV3_USDC→ETH"))
    H.add_edge(SwapEdge(eth, wbtc, R_in=100, R_out=2,
                        name="Curve_ETH→WBTC"))
    H.add_edge(SwapEdge(wbtc, usdc, R_in=10, R_out=30_000,
                        name="Balancer_WBTC→USDC"))
    H.add_edge(FlashRepayEdge(usdc, flash_state, interest=0.000,
                              name="FlashLoan_Repay"))

    return H


def build_example_2() -> Hypergraph:
    """
    例 2: 借贷 + DEX + 永续 = 三腿协同

    超图结构:
        ETH ──[borrow LTV=0.8]──→ Aave_ETH_collateral
         ↑                              ↑
         │                              │
         │  ┌─[swap DEX折价]── USDC ←───┘
         │  │                             [release]
         │  │                             │
         │  └──────→ Hyperliquid_ETH_short
         │                │
         └──[perp_close]──┘
    """
    H = Hypergraph("借贷 + DEX + 永续三腿协同")

    # 代币节点
    eth = H.add_node("ETH")
    usdc = H.add_node("USDC")

    # 仓位节点
    aave_col = H.add_node("Aave_ETH_collateral", "position")
    hl_short = H.add_node("Hyperliquid_ETH_short", "position")

    # 边 — 注意有些边从 USDC 出发，有些从仓位出发
    H.add_edge(BorrowEdge(eth, aave_col, ltv=0.8, name="Aave_Borrow_USDC"))
    H.add_edge(SwapEdge(usdc, eth, R_in=2_000_000, R_out=1_000,
                        name="DEX_USDC→ETH(折价)"))
    H.add_edge(PerpOpenEdge(eth, hl_short, leverage=3.0,
                            name="HL_Open_Short_ETH"))
    H.add_edge(PerpCloseEdge(hl_short, eth, P_open=2500, P_current=2450,
                             name="HL_Close_Short_ETH"))
    H.add_edge(SwapEdge(eth, usdc, R_in=500, R_out=1_100_000,
                        name="DEX_ETH→USDC(溢价)"))
    H.add_edge(RepayEdge(usdc, aave_col, interest_rate=0.02,
                         name="Aave_Repay"))
    H.add_edge(ReleaseEdge(aave_col, eth, name="Aave_Release_ETH"))

    return H


def build_example_3() -> Hypergraph:
    """
    例 3: 跨链三明治套利

    链A → 桥 → 链B → 桥 → 链A
    """
    H = Hypergraph("跨链三明治套利")

    # 链 A
    eth_a = H.add_node("ETH(A)")
    usdc_a = H.add_node("USDC(A)")

    # 链 B
    usdc_b = H.add_node("USDC(B)")
    eth_b = H.add_node("ETH(B)")

    # 状态节点
    flash_state = H.add_node("FlashLoan_State", "position")
    bridge_ab = H.add_node("Bridge_AB", "position")
    bridge_ba = H.add_node("Bridge_BA", "position")

    # 链 A: 闪电贷 → swap → 桥到 B
    H.add_edge(FlashLoanEdge(flash_state, eth_a, name="Aave_FlashLoan_ETH"))
    H.add_edge(SwapEdge(eth_a, usdc_a, R_in=500, R_out=1_000_000,
                        name="DEX_A_ETH→USDC"))
    H.add_edge(BridgeEdge(usdc_a, usdc_b, fee=0.001, delay=5.0,
                          name="Across_A→B"))

    # 链 B: front-run → back-run → 桥回 A
    H.add_edge(SwapEdge(usdc_b, eth_b, R_in=2_000_000, R_out=1_000,
                        name="DEX_B_FrontRun_USDC→ETH"))
    H.add_edge(SwapEdge(eth_b, usdc_b, R_in=1_050, R_out=2_100_000,
                        name="DEX_B_BackRun_ETH→USDC"))
    H.add_edge(BridgeEdge(usdc_b, usdc_a, fee=0.001, delay=5.0,
                          name="Across_B→A"))

    # 链 A: USDC → ETH → 还闪电贷
    H.add_edge(SwapEdge(usdc_a, eth_a, R_in=1_000_000, R_out=500,
                        name="DEX_A_USDC→ETH"))
    H.add_edge(FlashRepayEdge(eth_a, flash_state, interest=0.000,
                              name="FlashLoan_Repay"))

    return H


def build_protocol_stack() -> Hypergraph:
    """
    协议叠加演示：展示每加一层，路径空间和约束复杂度如何扩张

    层 1: DEX Swap (6 条边，4 个代币)
    层 2: + 借贷 (2 条边，1 个仓位)
    层 3: + 永续 (2 条边，1 个仓位)
    层 4: + 桥 (2 条边，1 个仓位)
    层 5: + 闪电贷 (2 条边，1 个仓位)
    """
    H = Hypergraph("协议叠加演示")

    # 基础代币
    usdc = H.add_node("USDC")
    eth = H.add_node("ETH")
    wbtc = H.add_node("WBTC")
    dai = H.add_node("DAI")

    # 仓位状态
    aave_col = H.add_node("Aave_ETH_collateral", "position")
    hl_short = H.add_node("HL_ETH_short", "position")
    bridge_state = H.add_node("Bridge_Arb_ETH", "position")
    flash_state = H.add_node("FlashLoan_State", "position")

    # === 层 1: 纯 DEX swap (6 条边) ===
    H.add_edge(SwapEdge(usdc, eth, R_in=1_000_000, R_out=500,
                        name="Uni_USDC→ETH"))
    H.add_edge(SwapEdge(eth, usdc, R_in=500, R_out=1_000_000,
                        name="Uni_ETH→USDC"))
    H.add_edge(SwapEdge(eth, wbtc, R_in=100, R_out=2,
                        name="Curve_ETH→WBTC"))
    H.add_edge(SwapEdge(wbtc, usdc, R_in=10, R_out=30_000,
                        name="Bal_WBTC→USDC"))
    H.add_edge(SwapEdge(usdc, dai, R_in=2_000_000, R_out=2_000_000,
                        name="Uni_USDC→DAI"))
    H.add_edge(SwapEdge(dai, eth, R_in=800, R_out=400,
                        name="Curve_DAI→ETH"))

    # === 层 2: 借贷 (2 条边) ===
    H.add_edge(BorrowEdge(eth, aave_col, ltv=0.8, name="Aave_Borrow_USDC"))
    H.add_edge(RepayEdge(usdc, aave_col, interest_rate=0.01,
                         name="Aave_Repay"))

    # === 层 3: 永续合约 (2 条边) ===
    H.add_edge(PerpOpenEdge(eth, hl_short, leverage=3.0,
                            name="HL_Open_Short_ETH"))
    H.add_edge(PerpCloseEdge(hl_short, eth, P_open=2500, P_current=2550,
                             name="HL_Close_Short_ETH"))

    # === 层 4: 跨链桥 (2 条边) ===
    H.add_edge(BridgeEdge(usdc, bridge_state, fee=0.001, delay=10.0,
                          name="Across_USDC→Arb"))
    H.add_edge(BridgeEdge(eth, bridge_state, fee=0.002, delay=15.0,
                          name="Across_ETH→Arb"))

    # === 层 5: 闪电贷 (2 条边) ===
    H.add_edge(FlashLoanEdge(flash_state, usdc,
                             name="Aave_FlashLoan_USDC"))
    H.add_edge(FlashRepayEdge(usdc, flash_state, interest=0.000,
                              name="FlashLoan_Repay"))

    return H


# ═══════════════════════════════════════════════
# 四、演示运行
# ═══════════════════════════════════════════════

def demo():
    print("=" * 66)
    print("  多协议套利超图（Hypergraph）构建与路径发现演示")
    print("=" * 66)

    # ─── 例 1: 闪电贷 + DEX 循环套利 ───
    print("\n" + "█" * 66)
    print("  【例 1】闪电贷 + DEX 循环套利")
    print("  超图：USDC → [flash] → [swap×3] → [flash_repay] → USDC")
    print("█" * 66)
    H1 = build_example_1()
    H1.summary()
    print("\n▶ 路径搜索: FlashLoan_State → FlashLoan_State (闪电贷循环)")
    paths = H1.find_paths("FlashLoan_State", "FlashLoan_State", max_hops=5)
    print(f"  找到 {len(paths)} 条循环路径")
    for i, path in enumerate(paths):
        print(f"\n  ─── 路径 {i+1}/{len(paths)} ───")
        H1.print_path(path, input_amount=100_000.0)

    # ─── 例 2: 借贷 + DEX + 永续 ───
    print("\n" + "█" * 66)
    print("  【例 2】借贷 + DEX + 永续 = 三腿协同")
    print("  超图：ETH → [borrow] → [swap折价] → [perp_open] → "
          "[perp_close] → [swap溢价] → [repay] → ETH")
    print("█" * 66)
    H2 = build_example_2()
    H2.summary()
    print("\n▶ 路径搜索: ETH → ETH (完整循环)")
    paths = H2.find_paths("ETH", "ETH", max_hops=8)
    print(f"  找到 {len(paths)} 条循环路径")
    for i, path in enumerate(paths):
        print(f"\n  ─── 路径 {i+1}/{len(paths)} ───")
        H2.print_path(path, input_amount=10.0)

    # ─── 例 3: 跨链三明治套利 ───
    print("\n" + "█" * 66)
    print("  【例 3】跨链三明治套利")
    print("  超图：ETH(A) → [flash] → [swap] → [bridge] → "
          "[front-run] → [back-run] → [bridge] → [swap] → [repay] → ETH(A)")
    print("█" * 66)
    H3 = build_example_3()
    H3.summary()
    print("\n▶ 路径搜索: FlashLoan_State → FlashLoan_State (跨链循环)")
    paths = H3.find_paths("FlashLoan_State", "FlashLoan_State", max_hops=10)
    print(f"  找到 {len(paths)} 条循环路径")
    for i, path in enumerate(paths):
        print(f"\n  ─── 路径 {i+1}/{len(paths)} ───")
        H3.print_path(path, input_amount=100.0)

    # ─── 竞争壁垒演示 ───
    print("\n" + "█" * 66)
    print("  【协议叠加演示】每加一层，路径空间和约束复杂度扩张")
    print("█" * 66)
    H4 = build_protocol_stack()
    H4.summary()

    # 统计各层路径数
    swap_nodes = ["USDC", "ETH", "WBTC", "DAI"]
    pos_count = len([n for n in H4.nodes.values()
                     if n.node_type == 'position'])
    type_counts = Counter(e.edge_type for e in H4.edges)
    print(f"\n▶ 层次化分析:")
    print(f"  DEX 层代币数:      {len(swap_nodes)}")
    print(f"  超图总节点数:       {len(H4.nodes)} (含 {pos_count} 个仓位状态)")
    print(f"  超图总边数:        {len(H4.edges)}")
    print(f"  边类型分布:")
    for t, c in type_counts.most_common():
        print(f"    [{t:12s}] {c} 条")

    # 路径空间对比
    print(f"\n  DEX 层路径 (USDC→ETH, 3 跳):")
    dex_paths = H4.find_paths("USDC", "ETH", max_hops=3)
    print(f"    {len(dex_paths)} 条")
    print(f"  全协议层路径 (USDC→ETH, 5 跳):")
    all_paths = H4.find_paths("USDC", "ETH", max_hops=5)
    print(f"    {len(all_paths)} 条")

    # 边际递减演示
    print(f"\n▶ 滑点演示：同一 swap 边，不同输入量下的边际价格")
    swap_edge = H4.edges[0]  # USDC→ETH, R_in=1M, R_out=500
    print(f"  {swap_edge.name} (R_in={swap_edge.R_in}, R_out={swap_edge.R_out})")
    for inp in [100, 1_000, 10_000, 100_000, 1_000_000]:
        out = swap_edge.f(inp)
        mp = swap_edge.marginal_price(inp)
        print(f"    输入 {inp:>10,}  → 输出 {out:>10,.2f}  (边际价格 {mp:.6f})")

    # ─── ASGM 凸优化演示 ───
    print("\n" + "█" * 66)
    print("  【ASGM 凸优化演示】")
    print("  图中展示：3 条平行路径，不同凹性，ASGM 找到最优分配")
    print("  场景：1000 USDC 均分给 3 个不同流动性的池")
    print("█" * 66)

    print("\n▶ 场景 1: 3 条平行 swap 路径（单 hop，不等边际价格）")
    usdc_n = Node("USDC", "token")
    eth_n = Node("ETH", "token")
    # 3 个平行边：大池/中池/小池
    edges = [
        SwapEdge(usdc_n, eth_n, R_in=2_000_000, R_out=1000, name="UniV3_USDC→ETH(大池)"),
        SwapEdge(usdc_n, eth_n, R_in=500_000, R_out=250, name="Curve_USDC→ETH(中池)"),
        SwapEdge(usdc_n, eth_n, R_in=50_000, R_out=25, name="Bal_USDC→ETH(小池)"),
    ]
    total_input = 1000.0
    print(f"  总输入: {total_input} USDC")
    print(f"  ┌─ 大池 (R_in=2M, R_out=1K): 流动性大, 滑点小")
    print(f"  ├─ 中池 (R_in=500K, R_out=250): 中等流动性")
    print(f"  └─ 小池 (R_in=50K, R_out=25): 流动性小, 大额滑点严重")
    print(f"\n  均匀分配 (各 33.3%):")
    uniform_out = sum(e.f(total_input / 3) for e in edges)
    uniform_mp = [e.marginal_price(total_input / 3) for e in edges]
    print(f"    总输出: {uniform_out:.4f} ETH")
    print(f"    边际价格: {[f'{mp:.4f}' for mp in uniform_mp]}")
    print(f"    最优条件: 不一致 → 有优化空间")

    weights, w_info = optimize_hop_weights(edges, total_input, verbose=True)
    opt_out = sum(edges[i].f(weights[i] * total_input) for i in range(len(edges)))
    print(f"\n  均衡分配 (ASGM 优化后):")
    print(f"    权重: {[f'{w:.4f}' for w in weights]}")
    print(f"    总输出: {opt_out:.4f} ETH")
    print(f"    边际价格: {[f'{mp:.4f}' for mp in w_info['marginal_prices']]}")
    print(f"    最优条件: {'✓ 一致' if abs(max(w_info['marginal_prices']) - min(w_info['marginal_prices'])) < 1e-6 else '✗ 不一致'}")
    improvement = (opt_out - uniform_out) / uniform_out * 100
    print(f"    改进: +{improvement:.4f}%")

    print(f"\n▶ 场景 2: 3 条不同路径（多跳，不等边际价格）")
    # 路径 1: 直接 swap（大池）
    path1 = [SwapEdge(usdc_n, eth_n, R_in=2_000_000, R_out=1000, name="直接大池")]
    # 路径 2: 双跳 USDC→DAI→ETH
    dai_n = Node("DAI", "token")
    path2 = [
        SwapEdge(usdc_n, dai_n, R_in=1_000_000, R_out=1_000_000, name="USDC→DAI"),
        SwapEdge(dai_n, eth_n, R_in=800_000, R_out=400, name="DAI→ETH"),
    ]
    # 路径 3: 三跳 USDC→WBTC→ETH （实际是两跳）
    wbtc_n = Node("WBTC", "token")
    path3 = [
        SwapEdge(usdc_n, wbtc_n, R_in=500_000, R_out=10, name="USDC→WBTC"),
        SwapEdge(wbtc_n, eth_n, R_in=5, R_out=100, name="WBTC→ETH"),
    ]

    paths = [path1, path2, path3]
    print(f"  路径 1: 直接 swap (大池) — 1 跳")
    print(f"  路径 2: USDC→DAI→ETH — 2 跳")
    print(f"  路径 3: USDC→WBTC→ETH — 2 跳")
    print(f"  总输入: {total_input} USDC")
    print(f"\n  均匀分配 (各 33.3%):")
    uniform_out = sum(path_output(p, total_input / 3) for p in paths)
    uniform_mp = [path_marginal_price(p, total_input / 3) for p in paths]
    print(f"    总输出: {uniform_out:.4f} ETH")
    print(f"    路径边际价格: {[f'{mp:.4f}' for mp in uniform_mp]}")

    W, asgm_info = asgm_optimize(paths, total_input, verbose=True)
    print(f"\n  ASGM 优化结果:")
    print(f"    权重: {[f'{w:.4f}' for w in W]}")
    print(f"    最终总输出: {asgm_info['J']:.4f} ETH")
    improvement = (asgm_info['J'] - uniform_out) / uniform_out * 100
    print(f"    改进: +{improvement:.4f}%")
    print(f"    收敛: {'✓' if asgm_info['converged'] else '✗'}")
    print(f"    迭代次数: {asgm_info['iterations']}")

    print(f"\n▶ 场景 3: 大额交易验证 ASGM 的数值稳健性")
    large_x = 100_000.0
    print(f"  总输入: {large_x:,} USDC (大额)")
    print(f"  均匀分配:")
    large_uniform = sum(path_output(p, large_x / 3) for p in paths)
    print(f"    总输出: {large_uniform:.4f} ETH")
    W_large, large_info = asgm_optimize(paths, large_x, verbose=True)
    print(f"\n  ASGM 优化结果:")
    print(f"    权重: {[f'{w:.4f}' for w in W_large]}")
    print(f"    总输出: {large_info['J']:.4f} ETH")
    improvement = (large_info['J'] - large_uniform) / large_uniform * 100
    print(f"    改进: +{improvement:.4f}%")
    # 大额时小池应该几乎被放弃（滑点太大）
    print(f"    验证: 大额时小池权重应趋近 0 ({W_large[2]:.4f})")

    print(f"\n▶ 收敛性演示: 记录每步 J 值")
    W_trace, trace_info = asgm_optimize(paths, total_input, verbose=False)
    J_history = trace_info["J_history"]
    print(f"  初始 J = {J_history[0]:.6f}")
    if len(J_history) > 1:
        print(f"  最终 J = {J_history[-1]:.6f}")
        print(f"  步数: {len(J_history)}")
        # 展示收敛速度
        deltas = [(J_history[i+1] - J_history[i]) for i in range(min(5, len(J_history)-1))]
        print(f"  前 5 步改进: {[f'{d:.6f}' for d in deltas]}")
        if len(J_history) > 10:
            late_deltas = [(J_history[i+1] - J_history[i]) for i in range(len(J_history)-6, len(J_history)-1)]
            print(f"  最后 5 步改进: {[f'{d:.2e}' for d in late_deltas]}")

    print("\n" + "=" * 66)
    print("  演示完成")
    print("=" * 66)


if __name__ == "__main__":
    demo()
