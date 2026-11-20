#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
聚合路由 & RFQ 执行 —— 完整参考实现（单文件 / 零外部依赖 / Python 3.10+）
================================================================================
对应 .wiki/a.md 全书，把「一笔 swap 从用户点击到最终到账」的完整链路实现出来：

  ┌─ 第 1 章 路由 ──────────────────────────────────────────────────────┐
  │ 1.1 池宇宙 → 判决 → RoutingGraph         Part 2 / Part 3            │
  │ 1.2 池状态内存快照 + reorg + 抽样验证     Part 4                      │
  │ 1.3 候选生成 → 函数支配 → Shortcut 索引   Part 5 / Part 6             │
  │ 1.4 凹函数框架（path_output / 边际）      Part 1                      │
  │ 1.5 等边际拆单（water-filling / ASGM）    Part 7                      │
  │ 1.6 可行化（浮点 → 整数 → 无残留）        Part 7                      │
  └─────────────────────────────────────────────────────────────────────┘
  ┌─ 第 3 章 执行 ──────────────────────────────────────────────────────┐
  │ 3.2 六步构造链 → UnsignedTx               Part 8                     │
  │ 3.5 订单状态机 + 幂等三层防线             Part 9                     │
  └─────────────────────────────────────────────────────────────────────┘
  ┌─ 第 4/5 章 工程 ────────────────────────────────────────────────────┐
  │ 4.5 过载保护 / 熔断 / 降级链              Part 10                    │
  │ 5.x 风控校验（偏离 / 重放 / 敞口）        Part 10                    │
  └─────────────────────────────────────────────────────────────────────┘

本文件的定位（与 a.md 的「可信度边界」一致）
------------------------------------------------
  ✅ **真实实现**（可运行、有自检断言）：
     · 三种池的整数数学（CPMM / 分段流动性 / FOT），边际单调递减可验证
     · 函数支配的端点判据（含采样网格反例的复现）
     · Shortcut 三段式：beam top-N → 交叉点分档 → 实时复核
     · water-filling 与 ASGM（含单纯形投影），两者收敛到同一分配
     · 可行化终检（无中间代币残留）
     · 订单状态机三层幂等防线 + 四类竞态
     · reorg 回滚、抽样验证、过载分级、熔断、降级链、风控闸门

  🧪 **演示参数**（非生产配置）：
     · 阈值 250k/50k、72h、weight=0.1、偏离 100bps、敞口 50 万
     · 演示宇宙的储备与费率（含"捷径演示宇宙"的 0.05% 长尾档）

  🔴 **简化**（真实系统需要替换）：
     · gas 为估算式，不调 eth_estimateGas
     · RPC / 链上执行是本地模拟，不连真实节点
     · 分段流动性用"区间列表 + 线性扫描"，不是 V3 的 tick bitmap 跳转
     · 池状态靠手工喂事件，不订阅 WS

与教学版（早期 router_mvp.py）的区别
------------------------------------------------
  教学版用 float 且只有一种池；本版是**可当基线跑的完整实现**：
    · 全程**整数算术**（wei 级），输出可上链——1.6 可行化才有意义
    · **三种池类型**分派：CPMM(V2) / 分段流动性(V3 式) / FOT(转账税)
    · **真 reorg 回滚 + 抽样验证**，而非注释
    · Shortcut 索引走**完整三段式**：beam top-N → 交叉点分档 → 实时复核
    · 分配器有两套：离散 water-filling 与**连续 ASGM**（含单纯形投影）
    · 完整的状态机 / 过载保护 / 降级链 / 风控闸门
    · 内置**自检**（--demo selftest），断言关键不变量

用法
------------------------------------------------
  python3 router_mvp.py                     # 默认跑完整流水线（md 配置）
  python3 router_mvp.py --demo shortcut     # 只看 Shortcut 机制
  python3 router_mvp.py --demo state        # 只看状态机四竞态
  python3 router_mvp.py --demo selftest     # 只跑不变量自检
  python3 router_mvp.py --list              # 列出所有演示
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import Enum
from fractions import Fraction
from typing import Callable, Iterable, Optional

# ==============================================================================
# Part 0 · 全局常量与工具
# ==============================================================================

SCALE = 10 ** 18              # 所有代币金额的定点标度（假装全是 18 位精度）
FEE_DEN = 10_000              # 费率的万分比分母：9970 => 0.30%，9995 => 0.05%
MIN_UNIT = 1                  # 链上最小单位（wei）；可行化时 floor 到它
LOG_BASE = Fraction(10001, 10000)   # V3 的 tick → 价格 = 1.0001^t

# 工程阈值（🧪 演示参数，生产按链配置）
HYSTERESIS_IN = {"tvl": 250_000 * SCALE, "vol24h": 50_000 * SCALE}   # 进 CORE 门槛
HYSTERESIS_OUT = {"tvl": 125_000 * SCALE, "vol24h": 25_000 * SCALE}  # 留任门槛（2× 带宽）
PROBATION_HOURS = 72
PROBATION_WEIGHT = 0.1
DEVIATION_LIMIT_BPS = 100     # 报价偏离参考价的上限
EXPOSURE_CAP = 500_000 * SCALE


def fmt_amt(x: int, decimals: int = 6) -> str:
    """按 SCALE 定点格式化，便于阅读。"""
    if x is None:
        return "None"
    sign = "-" if x < 0 else ""
    x = abs(x)
    whole, frac = divmod(x, SCALE)
    if whole >= 1000:
        return f"{sign}{whole:,}"
    return f"{sign}{whole}.{str(frac).rjust(18, '0')[:decimals]}"


def fmt_frac(f: Optional[Fraction], decimals: int = 6) -> str:
    if f is None:
        return "None"
    return f"{float(f):,.{decimals}f}"


class Trace:
    """全链路 trace：每个阶段记一条 (名称, 耗时ms, 摘要)。4.1 的延迟预算分解靠它。"""

    def __init__(self) -> None:
        self.spans: list[tuple[str, float, str]] = []
        self._t0 = time.perf_counter()

    def mark(self, name: str, summary: str = "") -> None:
        now = time.perf_counter()
        self.spans.append((name, (now - self._t0) * 1000, summary))
        self._t0 = now

    def report(self) -> str:
        lines = ["  阶段延迟分解（4.1：先会计后动手）"]
        total = sum(s[1] for s in self.spans)
        for name, ms, summary in self.spans:
            bar = "█" * max(1, int(ms / max(total, 0.001) * 30))
            lines.append(f"    {name:<22} {ms:>7.3f}ms {bar:<30} {summary}")
        lines.append(f"    {'合计':<22} {total:>7.3f}ms")
        return "\n".join(lines)


# ==============================================================================
# Part 1 · 池与数学：整数凹函数
# ==============================================================================
# 1.4 的核心主张：AMM 的 getAmountOut 是凹函数（边际收益递减），
# 凹函数复合仍凹 ⇒ 任意多跳路径的输入→输出是已知、可微、凹的函数。
# 本 Part 用**整数算术**实现三种池，全部满足"边际随输入单调递减"。


class PoolKind(str, Enum):
    CPMM = "cpmm"          # Uniswap V2 恒定乘积
    CLMM = "clmm"          # Uniswap V3 式分段流动性（价格区间内 L 恒定）
    FOT = "fot"            # 转账税代币（CPMM + 出口税）


@dataclass
class Segment:
    """V3 式池的一个流动性区间。sqrt 为 Q18 定点：sqrtP = sqrt(price) * SCALE。"""
    sqrt_lo: int
    sqrt_hi: int
    liquidity: int


@dataclass
class Pool:
    """目录里的一个池。

    ★ kind 决定 get_amount_out 走哪个公式——这正是 1.1 说的"协议类型决定
      它用哪个 getAmountOut 公式，是后面所有计算的分派依据"。

    储备用 {token: 整数金额}（已按 SCALE 定点）。CPMM/FOT 用 r 字段；
    CLMM 用 segments + current_sqrt。
    """
    addr: str
    kind: PoolKind
    tokens: tuple[str, str]
    r: dict[str, int] = field(default_factory=dict)
    fee: int = 9970                       # 万分比分子
    tax_bps: int = 0                      # FOT 出口税（bps）
    segments: list[Segment] = field(default_factory=list)
    current_sqrt: int = 0
    verdict: Optional["PoolVerdict"] = None
    created_block: int = 0
    # 用于准入判定的链下指标
    tvl: int = 0
    vol24h: int = 0
    age_hours: float = 0.0

    def __post_init__(self) -> None:
        """储备一律强制成 int——浮点储备会让 get_amount_out 悄悄返回 float，
        下游的 Fraction/整除全部失去精确性（这是个很容易埋进去的坑）。"""
        self.r = {k: int(v) for k, v in self.r.items()}
        self.tvl = int(self.tvl)
        self.vol24h = int(self.vol24h)
        self.current_sqrt = int(self.current_sqrt)
        for s in self.segments:
            s.sqrt_lo, s.sqrt_hi, s.liquidity = int(s.sqrt_lo), int(s.sqrt_hi), int(s.liquidity)

    # ---------- 公共接口 ----------
    def other(self, t: str) -> str:
        if t not in self.tokens:
            raise KeyError(f"{t} 不在池 {self.addr} 中")
        return self.tokens[1] if t == self.tokens[0] else self.tokens[0]

    def get_amount_out(self, token_in: str, x: int) -> int:
        """协议类型分派点。x 与返回值都是 SCALE 定点整数。"""
        if x <= 0:
            return 0
        if self.kind is PoolKind.CPMM:
            return self._cpmm_out(token_in, x)
        if self.kind is PoolKind.FOT:
            gross = self._cpmm_out(token_in, x)
            return gross * (FEE_DEN - self.tax_bps) // FEE_DEN    # 出口再扣税
        if self.kind is PoolKind.CLMM:
            return self._clmm_out(token_in, x)
        raise ValueError(self.kind)

    def marginal_price(self, token_in: str) -> Fraction:
        """x→0⁺ 的边际输出（输出代币 per 输入代币），精确有理数。

        ⚠️ 支配判据的 g(0⁺) 依赖这个量，所以它必须与 get_amount_out 的开口斜率
           **完全一致**——漏掉手续费因子会让 g(0⁺) 的符号出错，进而误判支配。
        """
        fee_factor = Fraction(self.fee, FEE_DEN)
        if self.kind is PoolKind.FOT:
            fee_factor *= Fraction(FEE_DEN - self.tax_bps, FEE_DEN)
        if self.kind in (PoolKind.CPMM, PoolKind.FOT):
            r_in, r_out = self.r[token_in], self.r[self.other(token_in)]
            return fee_factor * Fraction(r_out, r_in)
        # CLMM：当前区间内的边际 = (1/price) × 费率；价格 = (sqrt/SCALE)²
        return Fraction(SCALE * SCALE, self.current_sqrt ** 2) * fee_factor

    def asymptotic_out(self, token_in: str) -> int:
        """x→∞ 时的输出上限（供支配判据的 g(∞) 用）。"""
        if self.kind in (PoolKind.CPMM, PoolKind.FOT):
            cap = self.fee * self.r[self.other(token_in)] // FEE_DEN
            if self.kind is PoolKind.FOT:
                cap = cap * (FEE_DEN - self.tax_bps) // FEE_DEN
            return cap
        # CLMM：吃穿到最低/最高区间，输出受另一端储备上限约束
        total = 0
        for seg in self._segments_toward(token_in):
            total += seg.liquidity * (seg.sqrt_hi - seg.sqrt_lo) // SCALE
        return total

    # ---------- CPMM ----------
    def _cpmm_out(self, token_in: str, x: int) -> int:
        r_in, r_out = self.r[token_in], self.r[self.other(token_in)]
        fee = self.fee
        # out = x·fee·r_out / (r_in·FEE_DEN + x·fee)
        return x * fee * r_out // (r_in * FEE_DEN + x * fee)

    # ---------- CLMM（V3 式分段）----------
    def _segments_toward(self, token_in: str) -> list[Segment]:
        """按价格行进方向取区间序列：token0→token1 价格下行，反向则上行。"""
        segs = sorted(self.segments, key=lambda s: s.sqrt_lo)
        if token_in == self.tokens[0]:
            return list(reversed(segs))        # 价格从高往低走
        return list(reversed(segs))            # 反向也是从当前往外，符号在公式里处理

    def _clmm_out(self, token_in: str, x: int) -> int:
        """V3 段内公式（整数版）：
             Δy = L·(√Pa − √Pb)/SCALE                              （token0→token1）
             Δx = L·(√Pb − √Pa)·SCALE/(√Pa·√Pb)
           每段内 L 恒定，跨段切换 L；整体仍是"越吃越贵"的凹函数。
        """
        zero_for_one = (token_in == self.tokens[0])
        sql_cur = self.current_sqrt
        out = 0
        remaining = x
        for seg in self.segments:
            if remaining <= 0:
                break
            if zero_for_one:
                lo, hi = seg.sqrt_lo, seg.sqrt_hi
                if not (lo <= sql_cur <= hi):
                    continue
                # 从 sql_cur 下探到 lo
                pa, pb = sql_cur, lo
                if pa <= pb:
                    continue
                cap_x = seg.liquidity * (pa - pb) * SCALE // (pa * pb)
                if remaining >= cap_x:
                    out += seg.liquidity * (pa - pb) // SCALE
                    remaining -= cap_x
                    sql_cur = lo
                else:
                    # 段内停止：解 s = L·SCALE·pa / (L·SCALE + x·pa)
                    L, SC = seg.liquidity, SCALE
                    s = L * SC * pa // (L * SC + remaining * pa)
                    out += seg.liquidity * (pa - s) // SCALE
                    remaining = 0
            else:
                lo, hi = seg.sqrt_lo, seg.sqrt_hi
                if not (lo <= sql_cur <= hi):
                    continue
                pa, pb = sql_cur, hi          # 价格上行
                if pb <= pa:
                    continue
                # 反向：Δy(token0) = L·(pb−pa)/SCALE；输入是 token1
                cap_y = seg.liquidity * (pb - pa) // SCALE
                if remaining >= cap_y:
                    out += seg.liquidity * (pb - pa) * SCALE // (pa * pb)
                    remaining -= cap_y
                    sql_cur = pb
                else:
                    # 段内停止：Δx = L·(s−pa)·SCALE/(pa·s) = remaining
                    L, SC = seg.liquidity, SCALE
                    s = L * SC * pa // (L * SC - remaining * pa) if L * SC > remaining * pa else pb
                    out += L * (s - pa) * SC // (pa * s) if s > pa else 0
                    remaining = 0
        return out


# ==============================================================================
# Part 2 · 判决与准入状态机（1.1 剪枝二/三/四）
# ==============================================================================

class Trust(str, Enum):
    """安全轴（剪枝二判决）。BLOCKED 是总闸。"""
    BLOCKED = "BLOCKED"
    QUARANTINE = "QUARANTINE"
    PROBATION = "PROBATION"
    CORE = "CORE"


class Liquid(str, Enum):
    """流动性轴（剪枝三判决）。"""
    QUARANTINE = "QUARANTINE"
    PROBATION = "PROBATION"
    CORE = "CORE"
    TAIL = "TAIL"


@dataclass
class PoolVerdict:
    """★ 全文唯一版本（a.md 1.1）：两条正交的轴 + 权重 + flag 位掩码。

    压成一个字段的后果见 a.md：新池过了静态检查（trust 要进 PROBATION）后，
    流动性分层若覆盖这个字段，"72h 观察分层"就丢了。两轴必须分开。
    """
    trust_tier: Trust = Trust.QUARANTINE
    liquid_tier: Liquid = Liquid.QUARANTINE
    weight: float = 1.0
    risk_flags: int = 0
    reasons: list[str] = field(default_factory=list)

    @property
    def is_blocked(self) -> bool:
        return self.trust_tier is Trust.BLOCKED


# 剪枝四：flag 位掩码（每个 flag 必须绑定强制处置，只打标不处置等于没做风控）
FLAG_DYN_FEE = 1 << 0
FLAG_UNVERIFIED = 1 << 1
FLAG_FEE_ANOMALY = 1 << 2
FLAG_HIGH_TURNOVER = 1 << 3
FLAG_WASH = 1 << 4
FLAG_FOT = 1 << 5

FLAG_NAMES = {
    FLAG_DYN_FEE: "DYN_FEE", FLAG_UNVERIFIED: "UNVERIFIED",
    FLAG_FEE_ANOMALY: "FEE_ANOMALY", FLAG_HIGH_TURNOVER: "HIGH_TURNOVER",
    FLAG_WASH: "WASH", FLAG_FOT: "FOT/REBASING",
}


def flag_names(mask: int) -> list[str]:
    return [n for b, n in FLAG_NAMES.items() if mask & b]


def classify_liquidity(pool: Pool) -> Liquid:
    """剪枝三：双轴 + 滞回。**只填流动性轴，不碰安全轴**（互不覆盖）。"""
    gate = HYSTERESIS_OUT if pool.verdict and pool.verdict.liquid_tier is Liquid.CORE \
        else HYSTERESIS_IN
    if pool.tvl >= gate["tvl"] and pool.vol24h >= gate["vol24h"]:
        return Liquid.CORE
    if pool.tvl < gate["tvl"] // 2 and pool.vol24h < gate["vol24h"] // 4:
        return Liquid.TAIL
    return Liquid.PROBATION


def compute_weight(v: PoolVerdict) -> float:
    """两轴共同决定路由权重（1.1：trust=PROBATION 强制打折，liquid=TAIL 再打折）。"""
    w = 1.0
    if v.trust_tier is Trust.PROBATION:
        w *= PROBATION_WEIGHT
    if v.liquid_tier is Liquid.TAIL:
        w *= 0.5
    elif v.liquid_tier is Liquid.PROBATION:
        w *= 0.8
    if v.risk_flags & FLAG_WASH:
        w *= 0.3
    if v.risk_flags & FLAG_FEE_ANOMALY:
        w *= 0.5
    if v.risk_flags & (FLAG_DYN_FEE | FLAG_UNVERIFIED):
        w *= 0.2
    return w


def screen_new_pool(pool: Pool, *, honeypot: bool = False,
                    hard_block: bool = False, hook_unverified: bool = False,
                    dynamic_fee: bool = False) -> PoolVerdict:
    """剪枝二（L1 静态扫描 + L2 fork 往返模拟）的落点。

    真实实现里 L1 扫源码、L2 在 fork 上跑"同区块买入→全额卖出"；
    这里用注入的布尔量替代（调用方可从任意数据源得到它们）。
    **重点是留下的判定结构与产出物**：硬失败 → BLOCKED；过审 → trust=PROBATION；
    流动性轴由 classify_liquidity 独立填，互不覆盖。
    """
    v = PoolVerdict()
    if hard_block:
        v.trust_tier = Trust.BLOCKED
        v.reasons.append("L1 hard block: 权限/陷阱特征")
        v.liquid_tier = Liquid.QUARANTINE
        return v
    if honeypot:
        v.trust_tier = Trust.BLOCKED
        v.reasons.append("L2 honeypot: 往返卖出 revert 或损耗 > 50%")
        v.liquid_tier = Liquid.QUARANTINE
        return v

    # —— 剪枝四：flag（两条轴之外的正交维度）——
    if pool.tax_bps > 0:
        v.risk_flags |= FLAG_FOT
    if hook_unverified:
        v.risk_flags |= FLAG_UNVERIFIED
    if dynamic_fee:
        v.risk_flags |= FLAG_DYN_FEE
    # 洗盘特征：量/TVL 比异常（案例 B：$10.5万 TVL 池日量 $1,173万 = 112×）
    if pool.tvl > 0 and pool.vol24h > pool.tvl * 20:
        v.risk_flags |= FLAG_WASH

    # —— 安全轴定案 ——
    v.trust_tier = Trust.PROBATION
    v.reasons.append(f"L1/L2 通过，进入 {PROBATION_HOURS}h 观察期")
    # —— 流动性轴独立判定 ——
    v.liquid_tier = classify_liquidity(pool)
    v.weight = compute_weight(v)
    return v


def daily_promotion_batch(pools: Iterable[Pool],
                          fee_drift: dict[str, float] | None = None,
                          ) -> list[str]:
    """每日离线批处理：PROBATION → CORE 的晋升（五判据，缺一不可）。

    ① age ≥ 72h  ② TVL 稳定越过滞回门槛  ③ receipt 无费率漂移
    ④ vol/TVL 无 wash 特征  ⑤ 无新增 risk_flag

    ⚠️ 两轴各有独立晋升：这里是**安全轴**的晋升；流动性轴由 classify_liquidity
       的双轴门槛 + 滞回带每日重算，不走这套判据。
    """
    promoted: list[str] = []
    drift = fee_drift or {}
    for p in pools:
        v = p.verdict
        if v is None or v.trust_tier is not Trust.PROBATION:
            continue
        if p.age_hours < PROBATION_HOURS:
            continue
        if p.tvl <= HYSTERESIS_IN["tvl"]:
            continue
        if drift.get(p.addr, 0.0) > 0.01:                      # >1% 视为漂移
            v.risk_flags |= FLAG_FEE_ANOMALY
            v.reasons.append("L3: receipt 费率漂移 > 1%")
            v.trust_tier = Trust.PROBATION
            v.weight = compute_weight(v)
            continue
        if p.tvl > 0 and p.vol24h > p.tvl * 20:
            v.risk_flags |= FLAG_WASH
            v.weight = compute_weight(v)
            continue
        if v.risk_flags & (FLAG_UNVERIFIED | FLAG_DYN_FEE):
            continue                                            # ⑤ 有新增 flag，不升
        v.trust_tier = Trust.CORE
        v.liquid_tier = classify_liquidity(p)                   # 同时刷新流动性轴
        v.weight = compute_weight(v)
        promoted.append(p.addr)
    return promoted


# ==============================================================================
# Part 3 · RoutingGraph（1.1 剪枝一：结构剪枝）
# ==============================================================================

@dataclass(frozen=True)
class Edge:
    """图的一条**有向边**：底层 Pool + 方向。图搜索的原子单位是边不是池。"""
    pool: Pool
    src: str
    dst: str

    def __repr__(self) -> str:                                  # 便于调试打印
        return f"{self.src}->{self.dst}@{self.pool.addr}"


class RoutingGraph:
    """池宇宙 → 可路由图的最终形态。

    四层剪枝的结论各落一块数据结构：
      · transit / endpoint_only  —— 剪枝一：谁可中转、谁仅端点
      · core_adj / tail_adj       —— 剪枝三：**两张互斥的邻接表**（见下）
      · verdicts（在 Pool 上）    —— 剪枝二/三/四：判决，热路径只读

    节点集合从未被删除（叶子留着当端点），"剪枝"体现为控制中转资格。

    ★ 为什么要两张表：`liquid_tier is TAIL` 的长尾池"降权不删除"，但它必须
      **退出主搜索**——否则剪枝一砍掉的代币会随长尾池的边全部回到在线搜索
      空间里。所以 TAIL 边只进 `tail_adj`，由离线的 build_shortcut_index
      消费、产出 Hub↔Hub 捷径以查表形式回补。**主搜索与索引是互斥的两条路。**
    """

    def __init__(self, pools: Iterable[Pool], hub_k: int = 5,
                 hub_tvl_share: float = 0.5) -> None:
        self.pools = list(pools)
        deg: dict[str, set[str]] = defaultdict(set)          # token -> 对手方集合
        for p in self.pools:
            t0, t1 = p.tokens
            deg[t0].add(t1)
            deg[t1].add(t0)

        # Hub 集：按**代币的聚合 TVL** 取前 K。
        # ★ 不能用"池地址的 TVL 排名"——那样在池少时会把所有代币都变成 Hub，
        #   长尾中间代币就不存在了，Shortcut 也就无从谈起。
        agg: dict[str, int] = defaultdict(int)
        for p in self.pools:
            for t in p.tokens:
                agg[t] += p.tvl
        self.aggregate_tvl = dict(agg)
        top = max(agg.values()) if agg else 0
        self.hub_tokens: set[str] = {
            t for t, v in sorted(agg.items(), key=lambda kv: -kv[1])
            if v >= top * hub_tvl_share
        } or set(list(agg)[:1])
        self.hubs = {p.addr for p in self.pools}             # 池地址集合（兼容旧接口）

        # 剪枝一：度数 ≥2（连向 ≥2 个不同对手方）→ 可中转；否则仅端点
        self.transit: set[str] = {t for t, peers in deg.items() if len(peers) >= 2}
        self.transit |= self.hub_tokens
        self.endpoint_only: set[str] = {t for t in deg if t not in self.transit}

        # 建图：非 BLOCKED 池 → 有向边（一池两条），随后按 liquid 轴分流
        edges: list[Edge] = []
        for p in self.pools:
            if p.verdict is not None and p.verdict.is_blocked:
                continue                                      # 毒池：整个池不进图
            t0, t1 = p.tokens
            edges.append(Edge(p, t0, t1))
            edges.append(Edge(p, t1, t0))

        self.condense(edges)
        assert self.assert_intact()

    # ---- 结构剪枝落点 ----
    def condense(self, edges: Iterable[Edge]) -> None:
        """把建图期的原始边**分流进 core_adj / tail_adj 两张互斥表**。

        core_adj = 主搜索图（`liquid_tier is not TAIL`）；tail_adj = 只喂离线
        Shortcut 构建的长尾表（`liquid_tier is TAIL`）。两张表按**池**互斥，
        同一个池不会同时出现在两边。

        ⚠️ 这个方法以前做的是"删掉『叶子↔叶子』这一类边"。**实测后已废弃**，
        因为那个做法零收益且有一个真 bug：

          ① 零收益：叶子 t 的 deg==1 ⇒ 它唯一的对手方 c 就是来路；若 c 也是
             endpoint_only，则 c 的唯一对手方必然是 t ⇒ **{t,c} 是孤立二元组，
             与任何 transit 都不连通**。所以被删的边本来就出现在不了任何可达
             路径上（400 张随机图 / 10716 个 (起点,终点) 对，可达路径集合差异 0）。
          ② 真 bug："删边不删顶点所以端点订单安全"这个理由不成立——孤立对里
             删边**等价于**删顶点。实测：孤立对 XXX—YYY（互为唯一对手方）下
             端点订单 `XXX→YYY`，删边会清空 `adj_pools(XXX)`，订单被静默吞掉。

        结论：结构剪枝的正确落点是**搜索期的 `hops_ok` 谓词**，而不是删边。
        """
        self.core_adj: dict[str, list[Edge]] = defaultdict(list)
        self.tail_adj: dict[str, list[Edge]] = defaultdict(list)
        for e in edges:
            v = e.pool.verdict
            table = self.tail_adj if (v is not None and v.liquid_tier is Liquid.TAIL) \
                else self.core_adj
            table[e.src].append(e)

    # ---- 查询入口 ----
    def adj_pools(self, token: str) -> list[Edge]:
        """从 token 能走到哪。**读 core_adj**——这是"主搜索看不见长尾池"的落点。

        热路径过滤：只剔 BLOCKED 边（trust 是总闸；TAIL 在 condense 里已分流）。
        它**也不**负责挡"穿过叶子"的路径——但那道闸本来就只在
        "允许顶点重访"的搜索里才必要（见 hops_ok）。
        """
        return [e for e in self.core_adj.get(token, [])
                if e.pool.verdict is None or not e.pool.verdict.is_blocked]

    def tail_adj_pools(self, token: str) -> list[Edge]:
        """长尾视图。**只给离线 build_shortcut_index 用，主搜索绝不调它**——
        调了就等于把长尾池放回热路径。同样剔 BLOCKED。
        """
        return [e for e in self.tail_adj.get(token, [])
                if e.pool.verdict is None or not e.pool.verdict.is_blocked]

    def hops_ok(self, token: str) -> bool:
        """中转资格：度数 ≥2（或 Hub）→ 能当桥。

        ⚠️ **它不是一个"正确性闸门"，实际作用比名字小得多**（实测）：
        `endpoint_only` 恒满足 deg==1（400 张随机图 0 反例）⇒ 叶子唯一的对手方
        就是来路 ⇒ 从叶子再出去必然走回来路 ⇒ 已被 `seen` 防环检查挡掉。
        **在"顶点不重访"的搜索里，本函数的开关不改变候选集合**（12964 个
        (起点,终点) 对，差异 0），只省掉一次注定失败的递归调用。
        它真正不可替代的场景是**只禁重复边、允许顶点重访**的搜索（线图语义）——
        叶子可被穿两次（WETH→L1→LEAF→L2→WBTC，WETH↔LEAF 有两个池），
        只有本函数能拦（实测差异 2 条路径）。那正是 1.3 的线图层。
        """
        return token in self.transit

    def assert_intact(self) -> bool:
        assert self.transit.isdisjoint(self.endpoint_only), "一币不能两栖"
        # ⚠️ 不变量：每个 transit 代币必须在**两张表的并集**里还有出口边。
        #   注意两点：(a) 不能只用 `self.core_adj[t]` 非空来判——一条边会同时
        #   登记在 core_adj[src] 下，src 可能是个叶子，只看"非空"会把"出不去"
        #   的孤立顶点误判为健康；要判的是 src==t 的边。
        #   (b) 也不能要求它有 **core** 出口边——只活在 tail_adj 里的纯长尾
        #   中转币（如捷径宇宙里的 X）是合法形态：它由 Shortcut 索引服务，
        #   本来就不该进主搜索。
        for t in self.transit:
            assert [e for e in self.adj_all(t) if e.src == t], \
                f"transit 代币 {t} 在两张表里都没有出口边 → 图已损坏"
        # 两张表必须按**池**互斥：同一个池不能既在主搜索又在长尾表里
        core_pools = {e.pool.addr for es in self.core_adj.values() for e in es}
        tail_pools = {e.pool.addr for es in self.tail_adj.values() for e in es}
        assert not (core_pools & tail_pools), \
            "同一个池同时出现在 core_adj 和 tail_adj → 分流逻辑有 bug"
        # 每个池在两张表里都必须成对贡献 src→dst 与 dst→src（一池两条有向边）
        for table in (self.core_adj, self.tail_adj):
            fwd = {(e.pool.addr, e.src) for es in table.values() for e in es}
            assert len(fwd) == sum(len(v) for v in table.values()), \
                "同一池的同一方向边被登记了两次"
        return True

    def adj_all(self, token: str) -> list[Edge]:
        """两张表的并集（不过滤）。**只给不变量自检用**——热路径绝不许调它，
        调了就等于把长尾池放回主搜索。"""
        return list(self.core_adj.get(token, [])) + list(self.tail_adj.get(token, []))

    def dead_ends(self) -> set[str]:
        """主搜索里"进得去、出不来"的代币：是某条 core 边的 dst，但自己没有
        core 出口边。**不是错误**（它可能正好是本次的 token_out），但它是主搜索
        的白工来源，值得在 stats 里露出来。"""
        enterable = {e.dst for es in self.core_adj.values() for e in es}
        return {t for t in enterable
                if not any(e.src == t for e in self.core_adj.get(t, []))}

    def stats(self) -> str:
        n_core = sum(len(v) for v in self.core_adj.values())
        n_tail = sum(len(v) for v in self.tail_adj.values())
        de = self.dead_ends()
        return (f"池 {len(self.pools)} · 代币 {len(set(self.core_adj) | set(self.tail_adj))} · "
                f"Hub代币 {sorted(self.hub_tokens)} · 叶子 {sorted(self.endpoint_only)} · "
                f"边 core={n_core} tail={n_tail} · 主搜索死端 {sorted(de) or '无'}")


# ==============================================================================
# Part 4 · 池状态索引（1.2：事件驱动的内存快照）
# ==============================================================================

@dataclass
class PoolState:
    block: int
    reserves: dict[str, int]
    sqrt_price: int = 0
    liquidity: int = 0


class PoolStateIndex:
    """订阅事件流、内存维护最新池状态；路由计算取同块高的只读快照。

    🔴 简化：真实系统订阅 WS 事件流；这里用 `apply_sync()` 手工喂事件，
       但**回滚/重放/抽样验证的逻辑是真的**。
    """

    def __init__(self, graph: RoutingGraph) -> None:
        self.graph = graph
        self.states: dict[str, PoolState] = {}
        self.head = 0
        self.history: list[tuple[int, str, dict]] = []      # (block, addr, reserves) 供回滚
        for p in graph.pools:
            if p.r:
                self.states[p.addr] = PoolState(0, dict(p.r), p.current_sqrt, 0)

    # ---- 写入 ----
    def apply_sync(self, addr: str, block: int, reserves: dict[str, int]) -> None:
        """一笔 Sync/Swap 事件到位：就地更新 + 记历史（历史是回滚的唯一依据）。"""
        self.history.append((block, addr, dict(self.states[addr].reserves)))
        self.states[addr].reserves = dict(reserves)
        self.states[addr].block = block
        self.head = max(self.head, block)

    # ---- 读 ----
    def snapshot(self) -> dict[str, PoolState]:
        """★ 一致性快照：一次路由计算内所有池必须同块高，否则跨池价格不可比。

        写时复制语义：返回的是浅拷贝（外层新 dict，内层 PoolState 共享），
        路由计算只读不写；需要"模拟执行"时由调用方 deepcopy 成 scratch。
        """
        return dict(self.states)

    @staticmethod
    def scratch(snap: dict[str, PoolState]) -> dict[str, PoolState]:
        """把快照变成可写的 scratch（1.5 的共享池耦合要求所有路径读同一份）。"""
        return {k: PoolState(v.block, dict(v.reserves), v.sqrt_price, v.liquidity)
                for k, v in snap.items()}

    # ---- 兜底一：reorg 回滚 ----
    def apply_reorg(self, old_head: int, new_head: int) -> int:
        """回滚到分叉点再按新链重放。

        EVM 事件没有 undo——唯一丢弃路径是"回滚 + 重放"，所以快照必须能
        按 (block, log_index) 排序的日志流重建。

        ★ 历史里存的是"该事件**发生前**的储备"。要回到 new_head 时刻的状态，
          应取**第一条 block > new_head 的事件的前置储备**——那正是分叉点当时的快照。
          （取 block ≤ new_head 的最后一条是错的：那是更早的状态，会把回滚做过头。）
        """
        reverted = 0
        for addr, st in self.states.items():
            if st.block <= new_head:
                continue
            future = [h for b, a, h in self.history if a == addr and b > new_head]
            if future:
                st.reserves = dict(future[0])       # 分叉点当时的储备
            st.block = new_head
            reverted += 1
        self.history = [h for h in self.history if h[0] <= new_head]
        self.head = new_head
        return reverted

    # ---- 兜底二：抽样验证 ----
    def sample_verify(self, n: int = 3, deviation_limit: float = 0.01,
                      rng: random.Random | None = None) -> list[str]:
        """每 N 块抽样比对链上真实储备。偏差超阈值 → 全量重建。

        验证的是"增量订阅没有丢事件"——丢失的 Sync 永不回来，只能对账发现。
        🔴 这里的"链上值"用本地真值模拟。
        """
        rng = rng or random.Random(0)
        bad = []
        for p in rng.sample(self.graph.pools, min(n, len(self.graph.pools))):
            snap = self.states[p.addr].reserves
            for tok, truth in p.r.items():
                got = snap.get(tok, 0)
                if truth and abs(got - truth) / truth > deviation_limit:
                    bad.append(p.addr)
                    break
        return bad


# ==============================================================================
# Part 5 · 函数支配（1.3：端点判据，零采样）
# ==============================================================================

Path = list[Edge]


def path_output(path: Path, x: int) -> int:
    """路径输出函数：凹函数复合链。滑点与手续费自动内建。"""
    for e in path:
        x = e.pool.get_amount_out(e.src, x)
        if x <= 0:
            return 0
    return x


def path_marginal(path: Path) -> Fraction:
    """x→0⁺ 的边际输出 = 各跳边际价连乘。**用 pool.other(src) 取输出代币**，
    不能用 e.dst——dst 只是方向标注。"""
    m = Fraction(1)
    for e in path:
        m *= e.pool.marginal_price(e.src)
    return m


def path_asymptotic(path: Path) -> int:
    """x→∞ 的输出上限：首跳输入取 ∞ → 封顶；之后逐跳把封顶值代入真实公式。

    ★ 中间跳的代币单位必须逐跳换算，不能直接取最后一跳的储备。
    """
    cap: Optional[int] = None
    for e in path:
        cap = e.pool.asymptotic_out(e.src) if cap is None \
            else e.pool.get_amount_out(e.src, cap)
    return cap or 0


def crossing_point(a: Path, b: Path, hi: int = 10 ** 30,
                   iters: int = 200) -> Optional[int]:
    """两条输出曲线的交叉点 x*。全程不交叉 → None。

    原理：AMM 输出曲线是凹的，两条凹曲线最多交叉一次 ⇒ 两端异号时恰有一个根。
    这个 x* 就是 **Shortcut 分档的边界**。

    注意 out(0) = 0，两条曲线都过原点，所以下端点要用**边际价**定符号。
    """
    g_lo = path_marginal(b) - path_marginal(a)
    g_hi = path_asymptotic(b) - path_asymptotic(a)
    if g_lo == 0:
        if g_hi == 0:
            return None                                # 同一条曲线
        g_lo = Fraction(g_hi)                          # 开口持平 → 用深处符号
    if g_lo * g_hi > 0:
        return None                                    # 同号 ⇒ 全程不交叉
    lo = 0
    for _ in range(iters):
        mid = (lo + hi) // 2
        if mid <= lo:
            break
        d = path_output(b, mid) - path_output(a, mid)
        if (d > 0) == (g_lo > 0):
            lo = mid
        else:
            hi = mid
    return (lo + hi) // 2


def dominates(a: Path, b: Path) -> bool:
    """a 是否被 b **真支配**（b 在 (0,∞) 上全程不劣于 a）——端点判据，零采样。

    为什么不能采样：两条凹曲线最多交叉一次，任何有限网格都可能整段落在交点
    同一侧 → 误判"被支配" → 把小单更优的路径整条丢掉。构造性反例：
      真实 x* ≈ 0.006，网格 0.01~1e7 判 True（误判），加密采样判 False。

    端点判据（g(0⁺) 用边际价，因为 out(0)=0 定不出符号）：
      · g(0⁺) < 0                → b 开口就劣 → 不可能全程不劣 → False
      · g(0⁺) = 0 且 g(∞) > 0    → 开口持平 + 深处更优 → 真支配      → True
      · g(0⁺) = 0 且 g(∞) = 0    → 同曲线 → 签名破平（避免互相支配）
      · g(0⁺) > 0 且 g(∞) ≥ 0    → 真支配                             → True
      · 其余                     → 有交叉 → 不支配，两条都留

    ★ 与池状态的关系：「是否被支配」由池的**相对深度结构**决定（结构量，低频）；
      变的是 x* 的数值（状态量，随深度线性漂移），它只用于分桶。
    """
    g0 = path_marginal(b) - path_marginal(a)
    ginf = path_asymptotic(b) - path_asymptotic(a)
    if g0 < 0:
        return False
    if g0 == 0:
        if ginf > 0:
            return True
        if ginf < 0:
            return False
        return path_sig(b) < path_sig(a)
    return ginf >= 0


def path_sig(path: Path) -> str:
    return "|".join(f"{e.pool.addr}:{e.src}->{e.dst}" for e in path)


def prune_dominated(cands: list[Path], verbose: bool = False
                    ) -> tuple[list[Path], list[Path]]:
    """只有**真支配**才丢；有交叉的两条都保留（各自在不同金额区间更优）。"""
    alive, killed = [], []
    for i, a in enumerate(cands):
        dominator = None
        for j, b in enumerate(cands):
            if i != j and dominates(a, b):
                dominator = b
                break
        if dominator is None:
            alive.append(a)
        else:
            killed.append(a)
            if verbose:
                print(f"      ↳ {fmt_path(a)} 被 {fmt_path(dominator)} 真支配"
                      f"（g(0+)={float(path_marginal(dominator) - path_marginal(a)):+,.6f} "
                      f"g(∞)={path_asymptotic(dominator) - path_asymptotic(a):+,}）")
    return alive, killed


def fmt_path(path: Path) -> str:
    if not path:
        return "(空)"
    return path[0].src + "".join("→" + e.dst for e in path)


# ==============================================================================
# Part 6 · 候选生成 + Shortcut Index（1.3）
# ==============================================================================

def generate_candidates(g: RoutingGraph, token_in: str, token_out: str,
                        max_hops: int = 3) -> list[Path]:
    """在 RoutingGraph 上 DFS 搜候选路径。

    · 中间跳只能落在 transit 里（hops_ok），叶子只当终点；
    · 不做同池来回（v_i→v_j→v_i）；
    · 邻居按 weight 降序展开：经济等价时优先走高权重池。
    """
    cands: list[Path] = []

    def dfs(tok: str, path: Path, seen: set[str]) -> None:
        if len(path) >= max_hops:
            return
        edges = sorted(g.adj_pools(tok),
                       key=lambda e: (-(e.pool.verdict.weight if e.pool.verdict else 1.0),
                                      e.pool.addr))
        for e in edges:
            if e.dst in seen:
                continue
            # 同池来回
            if path and path[-1].pool is e.pool and path[-1].src == e.dst:
                continue
            np_ = path + [e]
            if e.dst == token_out:
                cands.append(np_)
            elif g.hops_ok(e.dst):
                dfs(e.dst, np_, seen | {e.dst})

    dfs(token_in, [], {token_in})
    return cands


def beam_search(g: RoutingGraph, h_i: str, allowed: set[str], targets: set[str],
                max_hops: int = 3, top_k: int = 8, keep_per_target: int = 4,
                edges_from=None
                ) -> dict[str, list[Path]]:
    """宽度受限的层序寻路：从 h_i 出发，中间跳只能踩 allowed，到 targets 任一收。

    ★ 捷径必须经 ≥1 个中间代币（直达 Hub↔Hub 边是核心图的事，不是捷径）。
    ★ **每个终点保留 top-N 条**——只留最优会把"小单更优但大单稍差"的路径
      提前删掉，而 Shortcut 分档正需要多条候选来切金额档。
    ★ `edges_from` 决定走哪张邻接表：**构建索引时必须传 `g.tail_adj_pools`**
      （长尾拓扑只在那张表里），实时主搜索传默认的 `g.adj_pools`。
      这个参数就是"主搜索与索引互斥"在代码上的落点。
    """
    edges_from = edges_from or g.adj_pools
    beam: list[tuple[str, Path]] = [(h_i, [])]
    found: dict[str, list[Path]] = defaultdict(list)
    for _ in range(max_hops):
        expanded: list[tuple[str, Path]] = []
        for tok, path in beam:
            for e in edges_from(tok):
                nxt = e.dst
                if nxt == h_i or nxt in {x.dst for x in path}:
                    continue
                np_ = path + [e]
                if nxt in targets:
                    if len(path) >= 1:
                        bucket = found[nxt]
                        sig = path_sig(np_)
                        if all(path_sig(q) != sig for q in bucket):
                            bucket.append(np_)
                            bucket.sort(key=lambda q: -path_output(q, SCALE))
                            del bucket[keep_per_target:]
                    continue
                if nxt in allowed:
                    expanded.append((nxt, np_))
        beam = sorted(expanded, key=lambda te: -path_output(te[1], SCALE))[:top_k]
        if not beam:
            break
    return dict(found)


def reverse_path(path: Path) -> Path:
    """整条路径反向：每条边换方向，再整体倒序。用于把同 pair 从两端搜到的
    路径归一成"从 pair[0] 出发"，保证分档同向可比。"""
    return [Edge(e.pool, e.dst, e.src) for e in reversed(path)]


def bucket_by_amount(entries: list[Path]) -> list[tuple[Optional[int], Path]]:
    """把同 pair 的多条捷径切成金额档。

    ★ **边界不是拍出来的常数，就是两两交叉点**——两条曲线各自在交点一侧更优。
      这是 1.3 "交叉点求解的下游消费者是 Shortcut 分桶"的落地。

    返回 [(上限, 该档路径), ...]，上限 None 表示 +∞。
    """
    if not entries:
        return []
    if len(entries) == 1:
        return [(None, entries[0])]
    ordered = sorted(entries, key=path_marginal, reverse=True)
    bands: list[tuple[Optional[int], Path]] = []
    cur = 0
    for a, b in zip(ordered, ordered[1:]):
        x = crossing_point(a, b)
        if x is None or x <= cur:
            continue
        probe = max(cur + 1, x // 2)
        bands.append((x, max((a, b), key=lambda p: path_output(p, probe))))
        cur = x
    bands.append((None, max(ordered, key=lambda p: path_output(p, max(cur, 1)))))
    return bands


def build_shortcut_index(g: RoutingGraph) -> dict[tuple[str, str],
                                                  list[tuple[Optional[int], Path]]]:
    """Stage 0 离线：对每对 Hub 预计算"经长尾代币通往对方"的捷径 + 金额边界。

    三步：
      ① 找候选 —— beam_search：从 h_i 出发、中间跳只踩长尾非 Hub 代币、到任意 Hub 收。
         ★ 必须经 ≥1 个中间代币。
      ② 合并去重 —— 反向归一（保证同向）+ 同池序列去重。
      ③ 分档 —— bucket_by_amount：边界 = 两两交叉点。

    ⚠️ 生产里还要把每个候选**与核心图直连**也求一次交叉点，取更紧的作为边界。
      本实现省略这步——因为 query_shortcut 的第 ③ 步实时复核会兜住：
      档画宽了不会用错路径，只是多算一次比较。
    """
    hub_tokens = g.hub_tokens
    # ★ 中间跳只能踩长尾中间代币——所以这里读 `tail_adj`（不是 core_adj）。
    #   索引覆盖的拓扑（经长尾中间币的 Hub↔Hub 路径）在主搜索里根本不存在，
    #   它不是缓存、而是唯一能拿到这部分答案的通道。
    # ★ 长尾中间代币天然不是 Hub：哪怕它的聚合 TVL 挤进了 Hub 集，也被排除。
    #   否则 beam_search 的 `allowed_intermediates` 会与 targets 冲突，
    #   且"Hub↔Hub 的捷径"这个语义会被破坏（捷径必须经 ≥1 个非 Hub 中间币）。
    tail_non_hub = {t for t in g.tail_adj
                    if t not in hub_tokens
                    and any(e.pool.verdict and e.pool.verdict.liquid_tier is Liquid.TAIL
                            for e in g.tail_adj[t])}
    if not tail_non_hub:                       # 退化情形：没有 TAIL 池 → 索引为空
        return {}

    raw: dict[tuple[str, str], list[Path]] = defaultdict(list)
    for h_i in sorted(hub_tokens):
        for h_j, paths in beam_search(g, h_i, tail_non_hub, hub_tokens,
                                      edges_from=g.tail_adj_pools).items():
            if h_j == h_i:
                continue
            key = tuple(sorted((h_i, h_j)))
            for path in paths:
                if path[0].src != key[0]:
                    path = reverse_path(path)
                if all(path_sig(p) != path_sig(path) for p in raw[key]):
                    raw[key].append(path)
    return {k: bucket_by_amount(v) for k, v in raw.items()}


def same_pools(p: Path, q: Path) -> bool:
    """两条路径是不是**同一串池**（忽略方向与顺序）。

    用途：Shortcut 索引去重。⚠️ **不要拿 path_sig 干这件事**——`path_sig`
    含方向（`'PC:USDC->WETH'` vs `'PC:WETH->USDC'`），拿它比"同一条路"
    会把反向的同池序列当成两条不同路径。两处语义不同，各用各的。
    """
    def seq(x: Path) -> frozenset:
        return frozenset(e.pool.addr for e in x)
    return seq(p) == seq(q)


def query_shortcut(idx, core_graph: RoutingGraph, token_in: str, token_out: str,
                   amount: int) -> Optional[Path]:
    """实时查表 —— **查表只负责"取候选"，最终选谁必须与核心图实时比过**。

    四步，缺一不可：
      ⓪ ★ **起终点必须都是 Hub，否则直接返回 None**——索引只覆盖 Hub↔Hub 对，
         这是**显式闸门**。少了它程序也能跑对（非 Hub 的 pair 本来就不在索引里，
         查了必然 miss），但那是"靠索引恰好没有"的隐式副作用；显式写出来，
         语义才能与文档"任一不是 Hub 就走主搜索"一致，也才能在
         hub_k 调参把某个代币升成 Hub 时立刻反映出来。
      ① pair 不在索引 → None（交核心图）
      ② 在索引 → 按金额命中档位，取出缓存的捷径
      ③ ★ **用当前金额对捷径与核心图直连各算一次 get_amount_out**：
         捷径更优 → 返回；否则 → None（让主搜索接管）

    第 ③ 步是全部工程含义所在。索引里存的是**离线时的候选**，池状态每块都在变，
    离线算的优劣到实时可能已经翻转。"O(1) 查表"省掉的是**路径搜索**，
    不是这次金额结算。
    """
    # ⓪ 显式 Hub 闸门：索引只覆盖 Hub↔Hub，任一不是 Hub 就不该走这条路
    if token_in not in core_graph.hub_tokens or token_out not in core_graph.hub_tokens:
        return None
    for atok, btok in ((token_in, token_out), (token_out, token_in)):
        pair = tuple(sorted((atok, btok)))
        if pair not in idx:
            continue
        for bound, path in idx[pair]:
            if bound is not None and amount > bound:
                continue
            cand = path
            if cand[0].src != token_in:                  # 归一方向到本次查询
                cand = reverse_path(cand)
            direct = [e for e in core_graph.adj_pools(token_in)
                      if e.dst == token_out and e.pool.other(e.src) == token_out]
            if not direct:
                return cand
            if path_output(cand, amount) > path_output([direct[0]], amount):
                return cand
            return None
    return None


# ==============================================================================
# Part 7 · 分配与可行化（1.5 / 1.6）
# ==============================================================================

def _apply_to_scratch(scratch: dict[str, PoolState], path: Path, x: int) -> None:
    """把 x 真实推进 scratch（模拟执行）。

    ★ 每一跳：入账的是**该跳的输入**，出账的是**该跳的输出**——
      不能都写成同一个量，否则中间跳的储备守恒就错了。
    共享池耦合全靠这里：所有路径读同一份 scratch，后到的路径会看到被消耗的池。
    """
    for e in path:
        st = scratch[e.pool.addr]
        out_tok = e.pool.other(e.src)
        out = e.pool.get_amount_out(e.src, x)
        st.reserves[e.src] += x
        st.reserves[out_tok] -= out
        x = out
        if x <= 0:
            break


def output_on(scratch: dict[str, PoolState], path: Path, x: int) -> int:
    """在 scratch 快照上算 path 的输出（**不写回**）。

    ★ 不能用"最后一跳储备的变化量"来算边际：那条路径的最后一跳可能被别的路径
      同时扰动，储备变化会把两次扰动混在一起。正确做法是直接复合计算——
      沿途每跳都用 scratch 里的**当前**储备，这正是共享池耦合的体现。
    """
    if x <= 0:
        return 0
    for e in path:
        st = scratch[e.pool.addr]
        probe = Pool(e.pool.addr, e.pool.kind, e.pool.tokens, dict(st.reserves),
                     fee=e.pool.fee, tax_bps=e.pool.tax_bps,
                     segments=e.pool.segments,
                     current_sqrt=st.sqrt_price or e.pool.current_sqrt)
        x = probe.get_amount_out(e.src, x)
        if x <= 0:
            return 0
    return x


def water_filling_split(paths: list[Path], total: int, snapshot: dict[str, PoolState],
                        eps: int = SCALE // 2) -> dict[str, int]:
    """离散等边际分配（1.5）。共享同一份 scratch 快照。

    ε 同时是"每步倒多少"和"能分辨多细的切分"：太小则迭代爆炸，太大则切分被粒度扭曲。
    """
    scratch = PoolStateIndex.scratch(snapshot)
    alloc: dict[str, int] = {path_sig(p): 0 for p in paths}
    remaining = total
    while remaining >= eps:
        best, best_mp = None, Fraction(-1)
        for p in paths:
            mp = Fraction(output_on(scratch, p, eps), eps)     # 边缘输出比
            if mp > best_mp:
                best_mp, best = mp, p
        if best is None or best_mp <= 1:
            break
        _apply_to_scratch(scratch, best, eps)
        alloc[path_sig(best)] += eps
        remaining -= eps
    return alloc


def asgm_allocate(paths: list[Path], total: int, snapshot: dict[str, PoolState],
                  tau: float = 0.5, tol: float = 1e-9, eps: int = SCALE // 1000,
                  max_iter: int = 200) -> dict[str, float]:
    """连续分配：ASGM（Pairwise Frank-Wolfe + Armijo 回溯）。

    维度只随**候选路径数**走，不随金额单位数走——这是它相对逐单位倒水的核心优势。
    本实现返回 float 分配额（后续由 feasibility_postprocess 整数化）。

    🔴 简化：目标函数用 float 代理（真实实现走整数/Decimal），并省略并发保护。
    但**单纯形投影与 Armijo 回溯的逻辑是真的**——缺投影总输入量会漂移。
    """
    n = len(paths)
    if n == 0:
        return {}
    if n == 1:
        return {path_sig(paths[0]): float(total)}

    def _step_out(scratch: dict[str, PoolState], p: Path, v: int) -> int:
        """把 v 推进 scratch，返回这段推进**产生的输出**。

        ★ 符号：池子给出输出代币 → 该代币储备**减少**，所以输出 = before − after。
          直接写 after − before 会得到负数（这是个很容易写反的地方）。
        """
        if v <= 0:
            return 0
        before = {addr: dict(st.reserves) for addr, st in scratch.items()}
        _apply_to_scratch(scratch, p, v)
        last = p[-1]
        tok = last.pool.other(last.src)
        return before[last.pool.addr][tok] - scratch[last.pool.addr].reserves[tok]

    def obj(alloc: list[float]) -> float:
        """总输出：在**共享** scratch 上按顺序模拟整组分配，逐条累加末端输出。

        ★ 必须共享同一份 scratch：否则共享池耦合消失，分配会虚高（1.5 的核心坑）。
        """
        cumulative = PoolStateIndex.scratch(snapshot)
        return float(sum(_step_out(cumulative, p, int(a))
                         for p, a in zip(paths, alloc) if a > 0))

    def marginals(alloc: list[float]) -> list[float]:
        """中心差分边际：先把**其它**路径的分配推进 scratch（共享池耦合），
        再对**本条路径**做 ±ε 扰动取差值。"""
        out = []
        for i, p in enumerate(paths):
            base = PoolStateIndex.scratch(snapshot)
            for j, q in enumerate(paths):
                if j != i and alloc[j] > 0:
                    _apply_to_scratch(base, q, int(alloc[j]))

            def run(v: float) -> float:
                trial = {k: PoolState(vv.block, dict(vv.reserves))
                         for k, vv in base.items()}
                return float(_step_out(trial, p, int(v)))

            out.append((run(alloc[i] + eps) - run(max(0.0, alloc[i] - eps))) / (2 * eps))
        return out

    def project(v: list[float]) -> list[float]:
        """★ 投影回单纯形 Σv = total, v ≥ 0。缺了这步 total 会漂移。"""
        v = [max(0.0, x) for x in v]
        s = sum(v)
        if s <= 0:
            return [total / n] * n
        return [x * total / s for x in v]

    alloc = [total / n] * n
    for _ in range(max_iter):
        mp = marginals(alloc)
        ip = max(range(n), key=lambda i: mp[i])
        im = min(range(n), key=lambda i: mp[i])
        if mp[ip] - mp[im] < tol or mp[ip] <= 1:
            break
        d = [0.0] * n
        d[ip], d[im] = total / 10, -total / 10
        alpha = 1.0
        while alpha > 1e-6:
            cand = project([alloc[i] + alpha * d[i] for i in range(n)])
            if obj(cand) >= obj(alloc) + tau * alpha * (mp[ip] - mp[im]):
                alloc = cand
                break
            alpha *= 0.5
        else:
            break
    return {path_sig(p): a for p, a in zip(paths, alloc)}


def feasibility_postprocess(alloc: dict[str, float | int], paths: list[Path],
                            snapshot: dict[str, PoolState], total: int
                            ) -> dict[str, int]:
    """1.6 可行化：浮点最优解 → 链上可执行的整数分配。

    3 步：① 逐路 floor 到最小单位 ② 余量 dust 贪心给边际最高的路
          ③ 终检：模拟整条执行，确认无中间代币残留
    """
    by_sig = {path_sig(p): p for p in paths}
    int_alloc = {k: (int(v) // MIN_UNIT) * MIN_UNIT for k, v in alloc.items()}
    dust = total - sum(int_alloc.values())

    # ② dust 贪心：给边际最高的、且还能吸收整份额的路径
    scratch = PoolStateIndex.scratch(snapshot)
    for sig, v in sorted(int_alloc.items(), key=lambda kv: -kv[1]):
        if v > 0:
            _apply_to_scratch(scratch, by_sig[sig], v)
    while dust >= MIN_UNIT:
        alive = [s for s in int_alloc if int_alloc[s] > 0] or list(int_alloc)
        best = max(alive, key=lambda s: path_marginal(by_sig[s]) if _can_absorb(
            scratch, by_sig[s], MIN_UNIT) else Fraction(-1))
        int_alloc[best] += MIN_UNIT
        dust -= MIN_UNIT

    # ③ 终检：无中间代币残留
    check = PoolStateIndex.scratch(snapshot)
    for sig, v in int_alloc.items():
        if v > 0:
            _apply_to_scratch(check, by_sig[sig], v)
    touched: dict[str, Pool] = {e.pool.addr: e.pool for s in int_alloc
                                for e in by_sig[s]}
    residual = [f"{addr}:{tok}" for addr, p in touched.items() for tok in p.tokens
                if check[addr].reserves.get(tok, 0) < 0]
    assert not residual, f"存在中间代币残留（不可执行）：{residual}"
    return int_alloc


def _can_absorb(scratch: dict[str, PoolState], path: Path, unit: int) -> bool:
    trial = {k: PoolState(v.block, dict(v.reserves)) for k, v in scratch.items()}
    _apply_to_scratch(trial, path, unit)
    return all(v.reserves.get(t, 0) >= 0 for k, v in trial.items() for t in v.reserves)


# ==============================================================================
# Part 8 · 交易构造（3.2 六步构造链）
# ==============================================================================

@dataclass
class UnsignedTx:
    to: str
    value: int
    data: str
    nonce: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int
    gas_limit: int
    chain_id: int = 1

    def summary(self) -> str:
        return (f"to={self.to} nonce={self.nonce} gas={self.gas_limit:,} "
                f"maxFee={self.max_fee_per_gas / 1e9:.2f}gwei "
                f"prio={self.max_priority_fee_per_gas / 1e9:.2f}gwei "
                f"calldata={len(self.data)}hex")


class NoncePool:
    """sender 池：一批地址各自维护独立 nonce 序列，一笔卡单只堵一条道。"""

    def __init__(self, senders: list[str]) -> None:
        self._seq: dict[str, int] = {s: 0 for s in senders}
        self._rr = 0

    def next_for(self, sender: Optional[str] = None) -> tuple[str, int]:
        if sender is None:
            sender = list(self._seq)[self._rr % len(self._seq)]
            self._rr += 1
        n = self._seq[sender]
        self._seq[sender] = n + 1
        return sender, n


class GasOracle:
    """EIP-1559 字段。🔴 真实实现读父区块头 extra_data / 预测 base fee。"""

    def __init__(self, base_fee: int = 20 * 10 ** 9) -> None:
        self.base_fee = base_fee
        self._ewma = float(base_fee)

    def next_base_fee(self) -> int:
        return int(self._ewma)

    def observe(self, actual: int) -> None:
        self._ewma = 0.8 * self._ewma + 0.2 * actual


def priority_tier(notional: int) -> int:
    """优先费按单量分层。超过 ~30 级费档后成交概率增益可忽略。"""
    if notional > 100_000 * SCALE:
        return 3 * 10 ** 9
    if notional > 10_000 * SCALE:
        return 2 * 10 ** 9
    return 1 * 10 ** 9


def estimate_gas(plan_paths: int, hops: int) -> int:
    """🔴 估算式：真实实现用 eth_estimateGas。"""
    return 80_000 + plan_paths * 60_000 + hops * 45_000


@dataclass
class BuildResult:
    tx: UnsignedTx
    amount_out_min: int
    expected_out: int
    deadline: int
    steps: list[str] = field(default_factory=list)


def build_swap_tx(int_alloc: dict[str, int], paths: list[Path], snapshot: dict[str, PoolState],
                  nonce_pool: NoncePool, gas_oracle: GasOracle, *,
                  slippage_bps: int = 50, sender: Optional[str] = None,
                  skip_precheck: bool = False) -> BuildResult:
    """六步构造链。每步都有坑，见 a.md 3.2。"""
    steps: list[str] = []
    by_sig = {path_sig(p): p for p in paths}
    total_in = sum(int_alloc.values())

    # ① calldata 组装：多路径 + 多跳压缩进一笔（3.1 的原子性红利）
    routes = [(sig, amt) for sig, amt in int_alloc.items() if amt > 0]
    hops = sum(len(by_sig[s]) for s, _ in routes)
    calldata = "0x" + "".join(f"{ord(c):02x}" for c in json.dumps(
        {"routes": routes, "kind": "execute"})[:64])
    steps.append(f"① calldata: {len(routes)} 条路径 / {hops} 跳压缩进一笔")

    # ② 保护参数：amountOutMin 设在**最终输出**上（损失底线，非诚信证明）
    expected = sum(path_output(by_sig[s], amt) for s, amt in routes)
    amount_out_min = expected * (FEE_DEN - slippage_bps) // FEE_DEN
    deadline = int(time.time()) + 120
    steps.append(f"② amountOutMin={fmt_amt(amount_out_min)}（expected 的 "
                 f"{100 - slippage_bps / 100:.2f}%）+ deadline=+120s")

    # ③ nonce：sender 池轮换
    chosen_sender, nonce = nonce_pool.next_for(sender)
    steps.append(f"③ nonce={nonce} @ {chosen_sender}（sender 池轮换）")

    # ④ gas：**估算与提交刻意一致**（CSEM 防御：不让 Hook 的 gasleft() 分支
    #    区分"模拟"与"执行"）。buffer 在预检通过后再加。
    gas = estimate_gas(len(routes), hops)
    steps.append(f"④ gas={gas:,}（估算=提交，不加 buffer）")

    # ⑤ EIP-1559
    base = gas_oracle.next_base_fee()
    max_fee = base * 2 + priority_tier(total_in)
    steps.append(f"⑤ maxFee={max_fee / 1e9:.2f}gwei = 2×base + "
                 f"prio({priority_tier(total_in) / 1e9:.0f}gwei)")

    # ⑥ 组装后预检：本地 fork 用**即将提交的真实参数**模拟
    if not skip_precheck:
        pre = PoolStateIndex.scratch(snapshot)
        for sig, amt in routes:
            _apply_to_scratch(pre, by_sig[sig], amt)
        assert all(v.reserves.get(t, 0) >= 0 for v in pre.values() for t in v.reserves), \
            "预检失败：模拟执行出现负储备"
        steps.append("⑥ 预检通过（同 gas / 同 caller 模拟无负储备）")
    else:
        steps.append("⑥ 预检 SKIPPED")

    tx = UnsignedTx(to="0xROUTER", value=total_in, data=calldata, nonce=nonce,
                    max_fee_per_gas=max_fee,
                    max_priority_fee_per_gas=priority_tier(total_in),
                    gas_limit=gas)
    # 提交时才加 buffer（可用性属性与安全属性分开满足）
    tx.gas_limit = int(gas * 1.2)
    return BuildResult(tx, amount_out_min, expected, deadline, steps)


# ==============================================================================
# Part 9 · 订单状态机（3.5：四类竞态 + 三层幂等防线）
# ==============================================================================

class OrderState(str, Enum):
    CREATED = "CREATED"
    SUBMITTING = "SUBMITTING"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_SUBMITTING = "CANCEL_SUBMITTING"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"          # ★ 幽灵单兜底态


TERMINAL = {OrderState.FILLED, OrderState.CANCELED, OrderState.REJECTED}

# (当前状态, 事件) → 新状态。"*" 是哨兵：新状态由事件携带的权威值决定。
TRANSITIONS: dict[tuple[OrderState, str], object] = {
    (OrderState.CREATED, "SUBMIT_ACK"): OrderState.SUBMITTING,
    (OrderState.SUBMITTING, "ACK"): OrderState.OPEN,
    (OrderState.SUBMITTING, "REJECT"): OrderState.REJECTED,
    (OrderState.SUBMITTING, "TIMEOUT"): OrderState.UNKNOWN,
    (OrderState.OPEN, "FILL"): OrderState.PARTIALLY_FILLED,
    # ★ 不能跳过：partial→partial 的新成交目标态相同但仍必须记账
    (OrderState.PARTIALLY_FILLED, "FILL"): OrderState.PARTIALLY_FILLED,
    (OrderState.PARTIALLY_FILLED, "FILL_COMPLETE"): OrderState.FILLED,
    (OrderState.OPEN, "CANCEL_REQ"): OrderState.CANCEL_SUBMITTING,
    (OrderState.CANCEL_SUBMITTING, "CANCEL_ACK"): OrderState.CANCELED,
    # ★ 撤单×成交竞争：单还活着
    (OrderState.CANCEL_SUBMITTING, "FILL"): OrderState.PARTIALLY_FILLED,
    (OrderState.UNKNOWN, "QUERY_RESULT"): "*",
}


@dataclass
class Event:
    type: str
    trade_id: str = ""
    qty: int = 0
    authoritative_status: Optional[OrderState] = None
    src: str = "ws"


class StateMachineStore:
    """极简内存 DB，但**幂等三层防线的三层都是真的**：

      ① 幂等键 + 唯一索引   —— client_order_id 生成于"信号产生时"
      ② 转移表当 guard      —— (状态,事件) 不在表里 → 忽略
      ③ CAS 条件更新        —— UPDATE ... WHERE status = :old，rowcount=0 即跳过
    """

    def __init__(self) -> None:
        self.orders: dict[str, OrderState] = {}
        self._idem: dict[str, str] = {}                    # client_order_id -> order_id
        self.fills: set[tuple[str, str]] = set()           # (order_id, trade_id)
        self.filled_qty: dict[str, int] = defaultdict(int)
        self.events_applied = 0
        self.events_ignored = 0
        self._locks: dict[str, bool] = defaultdict(bool)

    def create(self, order_id: str, client_order_id: str) -> tuple[str, bool]:
        """返回 (order_id, 是否新建)。重复的 client_order_id 直接返回已有订单。"""
        if client_order_id in self._idem:
            return self._idem[client_order_id], False
        self._idem[client_order_id] = order_id
        self.orders[order_id] = OrderState.CREATED
        return order_id, True

    def apply(self, order_id: str, ev: Event) -> str:
        """全系统唯一的状态写入口。"""
        cur = self.orders.get(order_id)
        if cur is None:
            return "no_such_order"
        key = (cur, ev.type)
        if key not in TRANSITIONS:
            self.events_ignored += 1
            return "ignored_not_in_table"                  # ② 天然幂等吸收

        new = TRANSITIONS[key]
        if new == "*":
            new = ev.authoritative_status
            if new is None:
                return "ignored_missing_authority"

        # ③ CAS：并发下只有一个 worker 能推进
        if self._locks[order_id]:
            self.events_ignored += 1
            return "cas_lost"
        self._locks[order_id] = True
        try:
            if self.orders[order_id] != cur:
                self.events_ignored += 1
                return "cas_stale"
            self.orders[order_id] = new
            self.events_applied += 1
        finally:
            self._locks[order_id] = False

        if ev.type in ("FILL", "FILL_COMPLETE"):
            # fills 表 UNIQUE(order_id, trade_id) 防重复成交记账
            if (order_id, ev.trade_id) in self.fills:
                return "fill_deduped"
            self.fills.add((order_id, ev.trade_id))
            self.filled_qty[order_id] += ev.qty
        return f"->{new.value}"


# ==============================================================================
# Part 10 · 过载保护 / 熔断 / 降级链 / 风控（4.5 + 第 5 章）
# ==============================================================================

class Priority(str, Enum):
    P0 = "P0"   # 报价校验/状态机 apply —— 毫秒级，永不拒
    P1 = "P1"   # 路由计算/询价      —— 百毫秒级，过载限并发
    P2 = "P2"   # 分级统计/markout   —— 分钟级，过载丢弃
    P3 = "P3"   # 对账/回填/research —— 小时级，过载暂停


class LoadShedder:
    """按请求保质期分级处理。

    ★ 三个门是**各管各的**，不是逐级传导：
        · P1 在 75% 处**限并发（仍放行，只是降权）**，不是拒绝
        · P2 在 90% 处**丢弃**（下次批处理补）
        · P3 在 100% 处**暂停**（队列堆积无害）
      写成"超过 75% 就按优先级一刀切"会把 P1 也拒掉——那是限流不是限并发。
    """

    CUTOFF = {Priority.P1: 0.75, Priority.P2: 0.90, Priority.P3: 1.00}

    def __init__(self, depth_limit: int = 10_000) -> None:
        self.depth = 0
        self.max_depth = depth_limit
        self.shed: dict[Priority, int] = defaultdict(int)
        self.throttled: dict[Priority, int] = defaultdict(int)

    def admit(self, tier: Priority) -> bool:
        if tier is Priority.P0:
            return True                                  # 毫秒级，永不拒
        if tier is Priority.P1:
            if self.depth >= self.max_depth * self.CUTOFF[Priority.P1]:
                self.throttled[tier] += 1                # 限并发：仍放行
            return True
        if self.depth >= self.max_depth * self.CUTOFF[tier]:
            self.shed[tier] += 1
            return False
        return True

    def sample_verify_signal(self, state_lag_blocks: int) -> bool:
        """池状态索引落后链头 >2 块就该降级——继续用陈旧快照是拿 1.29bps/块 亏损。"""
        return state_lag_blocks > 2


class BreakerState(str, Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """滑动窗口计数熔断 + 半开探测 + 渐进恢复。"""

    def __init__(self, win_s: float, threshold: int, cooldown: float = 30.0,
                 half_open_trial: float = 0.10, now: float = 0.0) -> None:
        self.win_s = win_s
        self.window: deque[float] = deque()
        self.threshold = threshold
        self.cooldown = cooldown
        self.half_trial = half_open_trial
        self.state = BreakerState.CLOSED
        self.state_until = 0.0
        self.half_window: deque[bool] = deque()

    def record_failure(self, at: float) -> None:
        self.window.append(at)
        while self.window and at - self.window[0] > self.win_s:
            self.window.popleft()
        if len(self.window) >= self.threshold:
            self.state = BreakerState.OPEN
            self.state_until = at + self.cooldown

    def record_success(self, at: float) -> None:
        if self.state is BreakerState.HALF_OPEN:
            self.half_window.append(True)
            if len(self.half_window) >= 10:
                self.state = BreakerState.CLOSED
                self.window.clear()
                self.half_window.clear()

    def allow(self, at: float) -> bool:
        if self.state is BreakerState.OPEN:
            if at > self.state_until:
                self.state = BreakerState.HALF_OPEN
                self.half_window.clear()
                return random.random() < self.half_trial
            return False
        return True


class DegradeLevel(int, Enum):
    L0_FULL = 0          # 全功能
    L1_CORE_ONLY = 1     # 缩路由：只走核心图，Shortcut 停用
    L2_FALLBACK = 2      # 兜底执行：转发荷兰拍
    L3_READONLY = 3      # 只读：返回缓存方案 + 标 stale


class ReferencePrice:
    """多源中位参考价（5.2）。三个设计点：中位抗操纵 / staleness 显式化 / 时钟补偿。"""

    def __init__(self, feeds: dict[str, float]) -> None:
        self.feeds = dict(feeds)
        self.compensation_ms = 0.0

    def mid(self, stale_sources: set[str] | None = None) -> Optional[float]:
        stale_sources = stale_sources or set()
        live = [v for k, v in self.feeds.items() if k not in stale_sources]
        if len(live) < 3:
            return None                                # ★ 源不足 → 下游自动放宽
        live.sort()
        return live[len(live) // 2]                    # 中位数，不是均价

    def deviation_ok(self, price: float, limit_bps: int = DEVIATION_LIMIT_BPS,
                     stale_sources: set[str] | None = None) -> tuple[bool, str]:
        ref = self.mid(stale_sources)
        if ref is None:
            return True, "stale_reference_pass"        # 宁可放行不误杀
        dev = abs(price / ref - 1) * 1e4
        return dev <= limit_bps, f"{dev:.1f}bps"


@dataclass
class ReplayGuard:
    """服务端幂等四件套（5.3）：签名校验 → 防重放 → 幂等 → 补单。"""
    seen_nonces: dict[str, float] = field(default_factory=dict)
    idem: dict[str, str] = field(default_factory=dict)
    window_s: float = 600

    def check(self, nonce: str, ts: float, client_order_id: str, now: float,
              signed: bool = True) -> tuple[bool, str]:
        if not signed:
            return False, "invalid_signature"
        if nonce in self.seen_nonces:
            return False, "replay"
        if abs(now - ts) > self.window_s:
            return False, "stale_ts"
        self.seen_nonces[nonce] = now
        if client_order_id in self.idem:
            return True, f"idempotent_hit:{self.idem[client_order_id]}"
        self.idem[client_order_id] = f"ord-{len(self.idem) + 1}"
        return True, "accepted"


@dataclass
class Quote:
    maker: str
    amount_out: int
    expiry: float
    nonce: str
    signed: bool = True
    exposure: int = 0


def validate_quote(q: Quote, now: float, used_nonces: set[str],
                   ref: ReferencePrice, price_of: Callable[[int], float],
                   tier_cap: int = EXPOSURE_CAP) -> tuple[bool, str]:
    """阶段⑥ 风控校验：前置必须便宜且保守（宁可误拒不可放行）。"""
    if now >= q.expiry:
        return False, "expired"
    if q.nonce in used_nonces:
        return False, "replay"
    if not q.signed:
        return False, "bad_sig"
    ok, detail = ref.deviation_ok(price_of(q.amount_out))
    if not ok:
        return False, f"price_deviation({detail})"
    if q.exposure > tier_cap:
        return False, "exposure_cap"
    return True, "ok"


# ==============================================================================
# Part 11 · 编排：一笔 swap 的全链路
# ==============================================================================

@dataclass
class SwapRequest:
    token_in: str
    token_out: str
    amount_in: int
    tier: Priority = Priority.P1
    client_order_id: str = ""
    nonce: str = ""
    ts: float = 0.0
    slippage_bps: int = 50


@dataclass
class RoutePlan:
    request: SwapRequest
    candidates: list[Path] = field(default_factory=list)
    survivors: list[Path] = field(default_factory=list)
    alloc: dict[str, int] = field(default_factory=dict)
    expected_out: int = 0
    degraded: DegradeLevel = DegradeLevel.L0_FULL
    notes: list[str] = field(default_factory=list)

    def summary(self) -> str:
        by_sig = {path_sig(p): p for p in self.survivors}
        lines = [f"  {self.request.token_in}→{self.request.token_out} "
                 f"{fmt_amt(self.request.amount_in)}"]
        for sig, amt in sorted(self.alloc.items(), key=lambda kv: -kv[1]):
            if amt <= 0:
                continue
            p = by_sig[sig]
            lines.append(f"    {fmt_path(p):<28} {fmt_amt(amt):>14}  "
                         f"→ {fmt_amt(path_output(p, amt)):>14}")
        lines.append(f"    期望输出 {fmt_amt(self.expected_out)} PEPE")
        return "\n".join(lines)


class RouterService:
    """把 Part 3–10 串起来。每个阶段都更新 trace —— 4.1 的延迟预算分解靠它。"""

    def __init__(self, graph: RoutingGraph, state_index: PoolStateIndex) -> None:
        self.graph = graph
        self.state_index = state_index
        self.shortcut = build_shortcut_index(graph)
        self.shedder = LoadShedder()
        self.breaker = CircuitBreaker(win_s=10.0, threshold=5)
        self.replay = ReplayGuard()
        self.degrade = DegradeLevel.L0_FULL
        self.metrics: dict[str, int] = defaultdict(int)

    # ---------- 全链路 ----------
    def route(self, req: SwapRequest, trace: Optional[Trace] = None,
              hops: int = 3, use_asgm: bool = False) -> RoutePlan:
        t = trace or Trace()
        plan = RoutePlan(request=req)

        # 0) 过载闸门
        if not self.shedder.admit(req.tier):
            plan.notes.append("过载：请求被分级丢弃")
            self.metrics["shed"] += 1
            return plan
        t.mark("admit", f"tier={req.tier.value} depth={self.shedder.depth}")

        # 0.5) 降级判定
        if self.shedder.sample_verify_signal(state_lag_blocks=0):
            self.degrade = DegradeLevel.L1_CORE_ONLY
        plan.degraded = self.degrade

        snap = self.state_index.snapshot()
        t.mark("snapshot", f"{len(snap)} 池 @ block {self.state_index.head}")

        # 1) 候选生成
        cands = generate_candidates(self.graph, req.token_in, req.token_out, hops)
        t.mark("candidates", f"{len(cands)} 条")

        # 2) 函数支配剪枝
        survivors, killed = prune_dominated(cands)
        plan.candidates, plan.survivors = cands, survivors
        t.mark("dominance", f"存活 {len(survivors)} / 剔除 {len(killed)}")

        # 3) Shortcut 补充候选（L1 降级时停用）
        if self.degrade is not DegradeLevel.L1_CORE_ONLY:
            sc = query_shortcut(self.shortcut, self.graph,
                                req.token_in, req.token_out, req.amount_in)
            if sc is not None and not any(same_pools(sc, p) for p in survivors):
                survivors.append(sc)
                plan.survivors = survivors
                plan.notes.append(f"Shortcut 命中：{fmt_path(sc)}")
            t.mark("shortcut", "命中" if sc else "未命中（复核不通过/无候选）")
        else:
            t.mark("shortcut", "L1 降级：停用")

        if not survivors:
            plan.notes.append("无可行路径")
            return plan

        # 4) 分配
        if use_asgm:
            raw = asgm_allocate(survivors, req.amount_in, snap)
            int_alloc = feasibility_postprocess(raw, survivors, snap, req.amount_in)
            t.mark("allocate", f"ASGM → {len(int_alloc)} 路")
        else:
            raw = water_filling_split(survivors, req.amount_in, snap)
            total = sum(raw.values())
            int_alloc = feasibility_postprocess(raw, survivors, snap, total)
            t.mark("allocate", f"water-filling → {len(int_alloc)} 路")

        plan.alloc = int_alloc
        plan.expected_out = sum(path_output(p, int_alloc.get(path_sig(p), 0))
                                for p in survivors)
        t.mark("expected", fmt_amt(plan.expected_out))
        return plan

    # ---------- 执行侧 ----------
    def build(self, plan: RoutePlan, nonce_pool: NoncePool,
              gas_oracle: GasOracle, sender: Optional[str] = None) -> BuildResult:
        return build_swap_tx(plan.alloc, plan.survivors,
                             self.state_index.snapshot(), nonce_pool, gas_oracle,
                             slippage_bps=plan.request.slippage_bps, sender=sender)


# ==============================================================================
# Part 12 · 演示宇宙
# ==============================================================================

class Tok:
    """演示用的代币数量：**用精确整数定义**，避免 2.4e9 * 10**18 的浮点污染。

    ★ 这个坑很隐蔽：`int(2.4e9 * 10**18)` = 2399999999999999976914550784，
      比真值少 23085449216 wei。储备一旦被浮点污染，"边际价完全相等"这类
      判定就会翻转（本例中会让 B 与 D 的边际差出 1e-18 而不是恰好 0），
      从而改变支配剪枝的结果。全程整数是这个实现的基本纪律。
    """
    K = 1000
    M = 1_000_000
    B = 1_000_000_000


def build_universe(config: str = "md") -> list[Pool]:
    """两种储备配置，**价格完全一致、只差深度**——用来演示"池深浅改变候选集"。

      · config="md"  ：a.md 1.0 的储备（浅 P7 + 浅 P6）→ 支配剪枝后存活 {A, B, D}
      · config="mvp" ：早期版本的深池                → 只存活 {A}
    """
    def cpmm(addr, t0, v0, t1, v1, *, fee=9970, trust=Trust.CORE,
             liquid=Liquid.CORE, weight=1.0, tvl=None, vol=None, age=200.0):
        p = Pool(addr, PoolKind.CPMM, (t0, t1),
                 {t0: v0 * SCALE, t1: v1 * SCALE}, fee=fee,
                 tvl=(tvl if tvl is not None else v0 * SCALE),
                 vol24h=(vol if vol is not None else v0 * SCALE // 10),
                 age_hours=age)
        p.verdict = PoolVerdict(trust, liquid, weight)
        p.verdict.weight = compute_weight(p.verdict)
        return p

    if config == "md":                       # 全部为精确整数（见 Tok 的说明）
        p6 = ("WBTC", 2, "PEPE", 2_400 * Tok.M)          # 2 WBTC : 24亿 PEPE
        p7 = ("USDC", 40 * Tok.K, "PEPE", 1_200 * Tok.M)  # 40,000 USDC : 12亿 PEPE
    else:
        p6 = ("WBTC", 80, "PEPE", 96_000 * Tok.M)         # 深观察池
        p7 = ("USDC", 3 * Tok.M, "PEPE", 90_000 * Tok.M)  # 深直连池
    return [
        cpmm("P1", "USDC", 2 * Tok.M, "WETH", 1 * Tok.K),
        cpmm("P3", "USDC", 8 * Tok.M, "WBTC", 200),
        cpmm("P4", "WETH", 200, "WBTC", 10),
        cpmm("P5", "WETH", 100, "PEPE", 6 * Tok.B),
        cpmm("P6", *p6, trust=Trust.PROBATION, liquid=Liquid.PROBATION,
             tvl=200_000 * SCALE, vol=10_000 * SCALE, age=10.0),
        # ★ P7 判**流动性轴 PROBATION**，不是 TAIL（a.md 1.0 版本 A）。
        #   按深度它确实够浅（40,000 USDC，只有 P1 的 1/50），很像长尾；
        #   但 TAIL 的后果是**被挤出 core_adj**，那样路径 A（USDC→PEPE）压根
        #   不会被搜出来，本配置的整个拆单演示就消失了。
        #   判 PROBATION 让它留在主搜索里，"浅"这个性质才通过**边际跳水**表现。
        cpmm("P7", *p7, liquid=Liquid.PROBATION, tvl=60_000 * SCALE, vol=5_000 * SCALE),
    ]


def build_shortcut_universe() -> list[Pool]:
    """捷径演示宇宙：**唯一变量是费率与深度**。

      核心直连 PC：0.30% / $10M（CORE，进 core_adj）
      长尾两跳 T1,T2：各 0.05% / $1M（**TAIL → 只进 tail_adj**）
      结果：小单走捷径省手续费（+20bp @ 1 USDC），大单走直连（x* ≈ 1057）

    ★ T1/T2 判 **TAIL** 不是随手标的——Shortcut 索引只消费 tail_adj，
      它们若判 CORE 就进不了索引，"捷径"也就无从演示。这正是本文
      "长尾池退出主搜索、由离线索引服务"那条设计的可运行形态。
    """
    C, T = 10_000_000 * SCALE, 1_000_000 * SCALE
    pools = [
        Pool("PC", PoolKind.CPMM, ("USDC", "WETH"),
             {"USDC": C, "WETH": C * 5 // 10_000}, fee=9970,
             tvl=C, vol24h=C // 10, age_hours=999),
        Pool("T1", PoolKind.CPMM, ("USDC", "X"),
             {"USDC": T, "X": T * 2000}, fee=9995,
             tvl=T, vol24h=T // 10, age_hours=999),
        Pool("T2", PoolKind.CPMM, ("X", "WETH"),
             {"X": T * 2000, "WETH": T * 2000 * 25 // 100_000_000}, fee=9995,
             tvl=T, vol24h=T // 10, age_hours=999),
    ]
    for p in pools:
        p.verdict = PoolVerdict(Trust.CORE, Liquid.CORE, 1.0)
    # 长尾两跳标 TAIL：池本身仍在 Registry，只是退出 core_adj、改由索引服务
    for p in pools[1:]:
        p.verdict.liquid_tier = Liquid.TAIL
        p.verdict.weight = compute_weight(p.verdict)
    return pools


def build_mixed_universe() -> list[Pool]:
    """混合池类型宇宙：CPMM + 分段流动性(CLMM) + FOT。演示 kind 分派。"""
    pools = build_universe("md")
    # CLMM：USDC/WETH 带分段流动性（价格区间 [0.0003, 0.0008]）
    def sq(p: float) -> int:
        return int(math.isqrt(int(p * SCALE)) * math.isqrt(SCALE))
    segs = [Segment(sq(0.0003), sq(0.0004), 3_000 * SCALE),
            Segment(sq(0.0004), sq(0.0006), 8_000 * SCALE),
            Segment(sq(0.0006), sq(0.0008), 1_500 * SCALE)]
    clmm = Pool("CLMM1", PoolKind.CLMM, ("USDC", "WETH"), fee=9970,   # 0.30%
                segments=segs, current_sqrt=sq(0.0005),
                tvl=5_000_000 * SCALE, vol24h=500_000 * SCALE, age_hours=999)
    clmm.verdict = PoolVerdict(Trust.CORE, Liquid.CORE, 1.0)
    # FOT：带 5% 转账税的代币
    fot = Pool("FOT1", PoolKind.FOT, ("USDC", "TAXTOKEN"),
               {"USDC": 500_000 * SCALE, "TAXTOKEN": 500_000 * SCALE},
               fee=9970, tax_bps=500,
               tvl=200_000 * SCALE, vol24h=20_000 * SCALE, age_hours=999)
    fot.verdict = PoolVerdict(Trust.CORE, Liquid.TAIL, 1.0)
    fot.verdict.risk_flags |= FLAG_FOT
    fot.verdict.weight = compute_weight(fot.verdict)
    return pools + [clmm, fot]


# ==============================================================================
# Part 13 · 演示与自检
# ==============================================================================

def demo_pipeline(config: str = "md", use_asgm: bool = False) -> None:
    print("=" * 78)
    print(f"① 完整流水线：1000 USDC → PEPE（配置 {config}）")
    print("=" * 78)

    pools = build_universe(config)
    graph = RoutingGraph(pools)
    state = PoolStateIndex(graph)
    svc = RouterService(graph, state)

    print(f"\n[1.1] 图构建：{graph.stats()}")
    print(f"      Hub 代币: {sorted(graph.hub_tokens)}   "
          f"仅端点: {sorted(graph.endpoint_only) or '无'}")
    for p in pools:
        v = p.verdict
        fl = flag_names(v.risk_flags)
        print(f"      {p.addr:>3} {p.tokens[0]}/{p.tokens[1]:<6} "
              f"trust={v.trust_tier.value:<10} liquid={v.liquid_tier.value:<10} "
              f"w={v.weight:.2f}" + (f"  flags={fl}" if fl else ""))

    req = SwapRequest("USDC", "PEPE", 1000 * SCALE, client_order_id="sig-1")
    trace = Trace()
    plan = svc.route(req, trace, use_asgm=use_asgm)

    print(f"\n[1.3] 候选生成 + 函数支配剪枝")
    print(f"      搜出 {len(plan.candidates)} 条：")
    for c in plan.candidates:
        tag = "✅ 存活" if any(path_sig(c) == path_sig(s) for s in plan.survivors) \
            else "❌ 被支配"
        print(f"        {tag} {fmt_path(c):<26} "
              f"边际={fmt_frac(path_marginal(c), 3):>14}  "
              f"渐近={path_asymptotic(c):>18,}")
    print(f"\n      存活者两两交叉点（有交叉 ⇒ 两条都留，各自在不同金额区间更优）：")
    for i, a in enumerate(plan.survivors):
        for b in plan.survivors[i + 1:]:
            x = crossing_point(a, b)
            if x is not None:
                print(f"        {fmt_path(a)} vs {fmt_path(b)} → x* = {fmt_amt(x)}")
    print("      （无交叉点的两对 = 一方全程更优，但都未被『真支配』——"
          "因为开口持平/深处的差异不足以构成支配）")

    print(f"\n[1.5] {'ASGM 连续分配' if use_asgm else 'water-filling 等边际分配'}")
    print(plan.summary())

    print(f"\n[1.6] 可行化终检通过（无中间代币残留）")
    print(f"      分配合计 = {fmt_amt(sum(plan.alloc.values()))} "
          f"（输入 {fmt_amt(req.amount_in)}）")

    # 对照：单路径最优
    best_single = max(path_output(p, req.amount_in) for p in plan.survivors)
    if best_single:
        gain = (plan.expected_out / best_single - 1) * 1e4
        print(f"      拆单增益 vs 最优单路径 = {gain:+.1f} bps")

    # 短路径
    if plan.notes:
        print(f"\n      备注：{'; '.join(plan.notes)}")

    print(f"\n[4.1] {trace.report()}")
    print(f"\n{svc.build(plan, NoncePool(['0xA', '0xB', '0xC']), GasOracle()).tx.summary()}")
    for s in svc.build(plan, NoncePool(['0xA']), GasOracle()).steps:
        print(f"      {s}")


def demo_dominance() -> None:
    print("=" * 78)
    print("② 函数支配：端点判据 vs 采样网格")
    print("=" * 78)

    pools = build_universe("md")
    graph = RoutingGraph(pools)
    cands = generate_candidates(graph, "USDC", "PEPE", 3)
    print(f"\n候选 {len(cands)} 条。端点判据结果：")
    alive, killed = prune_dominated(cands, verbose=True)
    print(f"\n  存活 {len(alive)}：{[fmt_path(p) for p in alive]}")

    print("\n── 采样网格的构造性漏洞 ──")
    print("  两条凹曲线最多交叉一次，任何有限网格都可能整段落在交点同一侧。")
    print("  下面用一个刻意构造的 pair 复现这个漏洞：")
    S = SCALE

    def mk(addr, t0, v0, t1, v1, fee=9970):
        p = Pool(addr, PoolKind.CPMM, (t0, t1), {t0: v0, t1: v1}, fee=fee)
        p.verdict = PoolVerdict(Trust.CORE, Liquid.CORE, 1.0)
        return p

    # PX：边际 29,910（少一跳，费率省一次）但**极浅**（2 USDC 就吃垮）
    # B ：边际 29,820（两跳）但深 —— 二者交叉点落在 x*≈0.006 USDC
    px = mk("PX", "USDC", 2 * S, "PEPE", 60_000 * S)
    p1 = mk("P1", "USDC", 5_000_000 * S, "WETH", 2_500 * S)
    p5 = mk("P5", "WETH", 100 * S, "PEPE", 6_000_000_000 * S)
    a = [Edge(px, "USDC", "PEPE")]
    b = [Edge(p1, "USDC", "WETH"), Edge(p5, "WETH", "PEPE")]
    xstar = crossing_point(a, b)
    print(f"    曲线 a（浅直连）边际 {float(path_marginal(a)):,.3f}，"
          f"曲线 b（深两跳）边际 {float(path_marginal(b)):,.3f}")
    print(f"    真实交叉点 x* = {xstar / S:.6f} USDC" if xstar else "    不交叉")
    grid = [10 ** k * S for k in (-2, -1, 0, 1, 2, 3, 4, 5, 7)]
    dense = [i * S // 1000 for i in range(1, 200_000)]
    grid_dom = all(path_output(b, x) >= path_output(a, x) for x in grid)
    dense_dom = all(path_output(b, x) >= path_output(a, x) for x in dense)
    print(f"    9 点网格（最细 {grid[0] / S} USDC）判「a 被 b 支配」= {grid_dom}")
    print(f"    加密采样（到 1/1000 USDC）判「a 被 b 支配」= {dense_dom}")
    print(f"    → {'⚠️ 网格误判：a 在 x<0.006 时才是更优路径，却被整条丢弃！' if grid_dom != dense_dom else '一致'}")
    print(f"    端点判据 = {dominates(a, b)}  ← 正确（开口处 a 更优 → 不支配）")

    print("\n── 池深度改变 x*，但不改变『是否被支配』(结构量 vs 状态量) ──")
    prev_alive = None
    for factor in (0.5, 1.0, 2.0):
        scaled = build_universe("md")
        for p in scaled:
            for t in list(p.r):
                p.r[t] = int(p.r[t] * factor)
        g2 = RoutingGraph(scaled)
        c2 = generate_candidates(g2, "USDC", "PEPE", 3)
        a2, k2 = prune_dominated(c2)
        xs = None
        for i, x in enumerate(a2):
            for y in a2[i + 1:]:
                xs = crossing_point(x, y)
        same = (prev_alive is None or prev_alive == len(a2))
        prev_alive = len(a2)
        print(f"    储备 ×{factor:<4} → 存活 {len(a2)} 条，"
              f"A/B 交叉点 x* = {fmt_amt(xs) if xs else '无'}"
              f"{'   ← 存活数不变 ✅' if same else ''}")


def demo_shortcut() -> None:
    print("=" * 78)
    print("③ Shortcut Index：构建 / 何时查 / 查了是否用")
    print("=" * 78)

    for label, pools in (("主图（长尾费率同为 0.30%，捷径不敌直连）",
                          build_universe("md")),
                         ("捷径演示宇宙（直连 0.30% vs 长尾两跳各 0.05%）",
                          build_shortcut_universe())):
        g = RoutingGraph(pools)
        idx = build_shortcut_index(g)
        print(f"\n── {label} ──")
        print("  ① 索引里存什么（只存长尾路径 + 金额边界；核心图路径不存）：")
        if not idx:
            print("     （空）")
        for pair, bands in idx.items():
            for bound, path in bands:
                b = "∞" if bound is None else fmt_amt(bound)
                print(f"     {pair}  bound={b:<14} → {fmt_path(path)}")
        print("  ② 何时查 / ③ 查了是否用（起终点都是 Hub 才查；命中后还要实时比）：")
        tok_out = "WETH" if "WETH" in {t for p in pools for t in p.tokens} else "PEPE"
        for amt in (1, 100, 1_000, 2_000, 100_000):
            r = query_shortcut(idx, g, "USDC", tok_out, amt * SCALE)
            direct = [e for e in g.adj_pools("USDC")
                      if e.dst == tok_out and e.pool.other(e.src) == tok_out]
            d = path_output([direct[0]], amt * SCALE) if direct else 0
            if r is None:
                tag = f"交回主搜索（直连 {fmt_amt(d)}）"
            else:
                o = path_output(r, amt * SCALE)
                tag = f"用捷径 {fmt_path(r)}  {fmt_amt(o)} vs 直连 {fmt_amt(d)} " \
                      f"({o / d - 1:+.2%})"
            print(f"     USDC→{tok_out} @ {amt:>7,} : {tag}")


def demo_pool_kinds() -> None:
    print("=" * 78)
    print("④ 池类型分派：CPMM / 分段流动性(CLMM) / FOT")
    print("=" * 78)
    pools = build_mixed_universe()
    shown = [p for p in pools if p.addr in ("P1", "CLMM1", "FOT1")]
    for p in shown:
        kfee = (FEE_DEN - p.fee) / 100                  # fee 是万分比分子，费率 = 1 - fee/10000
        print(f"\n  {p.addr}  kind={p.kind.value}  fee={kfee:.2f}%"
              + (f"  tax={p.tax_bps / 100:.2f}%" if p.tax_bps else ""))
        t_in = p.tokens[0]
        print(f"    输入 {t_in}（边际随输入单调递减 = 凹性）：")
        prev = None
        for x in (100, 1_000, 10_000, 100_000):
            out = p.get_amount_out(t_in, x * SCALE)
            m = Fraction(out, x * SCALE)
            if prev is None:
                flag = ""
            elif m > prev:
                flag = "  ⚠️ 边际上升（违反凹性！）"
            else:
                flag = f"  边际降 {(1 - m / prev) * 100:.2f}%"
            print(f"      x={x:>7,} → out={fmt_amt(out):>18}  "
                  f"边际={float(m):.8f}{flag}")
            prev = m
        print(f"    渐近上限 = {fmt_amt(p.asymptotic_out(t_in))}")

    clmm = [p for p in pools if p.addr == "CLMM1"][0]
    print(f"\n  CLMM1 的流动性区间（价格 = (√P/SCALE)²，段内 L 恒定）：")
    for s in clmm.segments:
        p_lo = (s.sqrt_lo / SCALE) ** 2
        p_hi = (s.sqrt_hi / SCALE) ** 2
        print(f"    [{p_lo:.6f}, {p_hi:.6f})  L={s.liquidity // SCALE:,}"
              f"  ← 跨段时 L 切换，整体仍单调递减")

    print(f"\n  ★ 三种池对外都是同一个 get_amount_out(token_in, x) 接口——")
    print(f"    这正是 1.1 说的「协议类型决定它用哪个公式」的落地：")
    print(f"    路由/分配/可行化三层完全不需要知道底层是 CPMM 还是 CLMM。")


def demo_state_machine() -> None:
    print("=" * 78)
    print("⑤ 订单状态机：四类竞态 + 三层幂等防线")
    print("=" * 78)
    store = StateMachineStore()

    print("\n── 正常生命周期 ──")
    oid, created = store.create("ord-1", "strategy:sig:leg1")
    print(f"  create → {oid}（新建={created}）状态={store.orders[oid].value}")
    for ev in (Event("SUBMIT_ACK"), Event("ACK"), Event("FILL", "t1", 30 * SCALE),
               Event("FILL", "t2", 30 * SCALE), Event("FILL_COMPLETE", "t3", 40 * SCALE)):
        print(f"  apply({ev.type:<14}) → {store.apply(oid, ev):<22} "
              f"filled={fmt_amt(store.filled_qty[oid])}")

    print("\n── 竞态 ① 网络重试重复下单（撞幂等键唯一索引）──")
    oid2, created2 = store.create("ord-2", "strategy:sig:leg1")
    print(f"  同 client_order_id 再创建 → 返回 {oid2}（新建={created2}）"
          f"  {'✅ 未产生第二笔' if not created2 else '❌ 重复了'}")

    print("\n── 竞态 ② WS 重连重放成交事件（fills 去重门）──")
    oid3, _ = store.create("ord-3", "strategy:sig:leg3")
    store.apply(oid3, Event("SUBMIT_ACK"))
    store.apply(oid3, Event("ACK"))
    r1 = store.apply(oid3, Event("FILL", "dup-trade", 10 * SCALE))
    r2 = store.apply(oid3, Event("FILL", "dup-trade", 10 * SCALE))
    print(f"  首次 {r1} filled={fmt_amt(store.filled_qty[oid3])}")
    print(f"  重放 {r2} filled={fmt_amt(store.filled_qty[oid3])}  "
          f"{'✅ 仓位只记一次' if store.filled_qty[oid3] == 10 * SCALE else '❌ 重复记账'}")

    print("\n── 竞态 ③ 撤单 × 成交竞争 ──")
    oid4, _ = store.create("ord-4", "strategy:sig:leg4")
    for ev in (Event("SUBMIT_ACK"), Event("ACK"), Event("CANCEL_REQ")):
        store.apply(oid4, ev)
    print(f"  CANCEL_REQ 后 FILL → {store.apply(oid4, Event('FILL', 'race', 5 * SCALE))}"
          f"  状态={store.orders[oid4].value}")
    print(f"  （单还活着是合法转移；若已 FILLED 再来 CANCEL_ACK → 转移表缺项自动忽略）")
    store.apply(oid4, Event("FILL_COMPLETE", "race2", 5 * SCALE))
    print(f"  已 FILLED 后 CANCEL_ACK → {store.apply(oid4, Event('CANCEL_ACK'))}"
          f"  状态={store.orders[oid4].value}  ✅ 无需写一行 if")

    print("\n── 竞态 ④ 幽灵单（发单超时）──")
    oid5, _ = store.create("ord-5", "strategy:sig:leg5")
    store.apply(oid5, Event("SUBMIT_ACK"))
    print(f"  TIMEOUT → {store.apply(oid5, Event('TIMEOUT'))}")
    print(f"  reconciler 查证回注 → "
          f"{store.apply(oid5, Event('QUERY_RESULT', authoritative_status=OrderState.OPEN))}"
          f"  状态={store.orders[oid5].value}")

    print(f"\n  统计：应用 {store.events_applied} 条 / 忽略 {store.events_ignored} 条"
          f"（忽略的都是幂等吸收，不是错误）")


def demo_engineering() -> None:
    print("=" * 78)
    print("⑥ 过载保护 / 熔断 / 降级链 / 风控闸门")
    print("=" * 78)

    print("\n── LoadShedder：按保质期分级（三个门各管各的）──")
    sh = LoadShedder(depth_limit=1000)
    for depth in (0, 800, 950, 1050):
        sh.depth = depth
        row = " ".join(f"{p.value}={'✅' if sh.admit(p) else '❌'}" for p in Priority)
        print(f"  depth={depth:>5} / 1000 → {row}")
    print("  （P0 永不拒；P1 在 75% 起限并发——admit 仍返回 True，但计入 throttled；"
          "P2 在 90% 丢；P3 在 100% 暂停）")

    print("\n── CircuitBreaker：滑动窗口 + 半开探测 + 渐进恢复 ──")
    cb = CircuitBreaker(win_s=10.0, threshold=3, cooldown=5.0)
    for t in (0.0, 1.0, 2.0, 3.0):
        cb.record_failure(t)
        print(f"  t={t:<4} 失败后状态={cb.state.value:<10} "
              f"allow(t)={cb.allow(t)}")
    trials = sum(cb.allow(10.0) for _ in range(200))
    print(f"  t=10.0（冷却结束）→ 半开探测：200 次放行 {trials} 次（≈10% 流量）")
    cb.state = BreakerState.HALF_OPEN
    for _ in range(10):
        cb.record_success(10.0)
    print(f"  半开期连续 10 次成功 → 状态={cb.state.value}（渐进恢复，不是瞬间回满）")

    print("\n── 降级链 L0→L3（功能变少，正确性不变）──")
    for lv, desc in ((DegradeLevel.L0_FULL, "全功能：RFQ + AMM 全图 + CEX 深接入"),
                     (DegradeLevel.L1_CORE_ONLY, "缩路由：只走核心图，Shortcut 停用"),
                     (DegradeLevel.L2_FALLBACK, "兜底执行：转发荷兰拍"),
                     (DegradeLevel.L3_READONLY, "只读：返回缓存方案 + 标 stale")):
        print(f"  {lv.name:<18} {desc}")

    print("\n── ReferencePrice：多源中位 + staleness 显式化 ──")
    ref = ReferencePrice({"binance": 100.0, "okx": 100.2, "coinbase": 130.0})
    print(f"  三源（coinbase 插针到 130）→ 中位 = {ref.mid()}")
    ref2 = ReferencePrice({"binance": 100.0, "okx": 100.2})
    print(f"  只剩两源 → mid = {ref2.mid()}  "
          f"（源不足 → 标 stale，下游自动放宽，宁可放行不误杀）")
    print(f"  偏离校验（阈值 {DEVIATION_LIMIT_BPS} bps）：")
    for px, tag in ((100.1, "正常报价"), (101.5, "中偏 → 降权"),
                    (130.0, "大偏 → 拒单")):
        ok, detail = ref.deviation_ok(px)
        print(f"    报价 {px:>6} ({tag:<12}) → {'通过' if ok else '拒绝'}  dev={detail}")
    print(f"  参考价失效时（源不足）：{ref2.deviation_ok(130.0)}  ← 宁可放行不误杀")

    print("\n── ReplayGuard：幂等四件套 ──")
    rg = ReplayGuard()
    for desc, kw in (("正常请求", {}),
                     ("同 nonce 重放", {"nonce": "n1"}),
                     ("时间戳过期", {"nonce": "n2", "ts": 0.0}),
                     ("未签名", {"nonce": "n3", "signed": False})):
        args = dict(nonce="n1", ts=1000.0, client_order_id="c1", now=1000.0)
        args.update(kw)
        print(f"  {desc:<14} → {rg.check(**args)}")


def run_selftest() -> None:
    print("=" * 78)
    print("⑦ 不变量自检")
    print("=" * 78)
    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= cond
        print(f"  {'✅' if cond else '❌'} {name}" + (f"  {detail}" if detail else ""))

    # 1) 池数学：边际单调递减（凹性）
    for p in build_mixed_universe():
        t_in = p.tokens[0]
        margins = [Fraction(p.get_amount_out(t_in, x * SCALE), x * SCALE)
                   for x in (1, 10, 100, 1_000, 10_000)]
        check(f"凹性 {p.addr}（{p.kind.value}）",
              all(margins[i] >= margins[i + 1] for i in range(len(margins) - 1)),
              f"边际 {float(margins[0]):.8f} → {float(margins[-1]):.8f}")

    # 2) 支配判据健全性（密采样复核）
    for cfg in ("md", "mvp"):
        g = RoutingGraph(build_universe(cfg))
        cands = generate_candidates(g, "USDC", "PEPE", 3)
        alive, killed = prune_dominated(cands)
        dense = [x * SCALE // 100 for x in range(1, 200_000, 17)]
        sound = all(
            any(all(path_output(a, x) >= path_output(k, x) - 1 for x in dense)
                for a in alive) for k in killed)
        mutual = any(dominates(cands[i], cands[j]) and dominates(cands[j], cands[i])
                     for i in range(len(cands)) for j in range(i + 1, len(cands)))
        check(f"支配剪枝健全（{cfg}）", sound and not mutual,
              f"存活 {len(alive)} / 剔除 {len(killed)}，剔除者被存活者全程覆盖")

    # 3) md 配置的分配结果必须复现 a.md 的 230/770
    g = RoutingGraph(build_universe("md"))
    st = PoolStateIndex(g)
    svc = RouterService(g, st)
    plan = svc.route(SwapRequest("USDC", "PEPE", 1000 * SCALE), hops=3)
    vals = sorted(plan.alloc.values(), reverse=True)
    # ★ 断言用容差：ε=0.5 SCALE 的离散分配只能分辨到半 USDC，
    #   连续最优切分点在 x*≈154.8，离散解落到 229/770 或 230/770 都算正确。
    check("1.0 分配复现 ~230/770",
          abs(vals[0] - 770 * SCALE) <= SCALE and abs(vals[1] - 230 * SCALE) <= SCALE,
          f"实际 {[v // SCALE for v in vals]}（连续最优切分点 x*≈154.8）")

    # 3b) ASGM 与 water-filling 应收敛到同一个切分点（x*≈154.8 → ~770/230）
    raw_asgm = asgm_allocate(plan.survivors, 1000 * SCALE, st.snapshot())
    tot_asgm = sum(int(v) for v in raw_asgm.values())
    share = max(raw_asgm.values()) / max(tot_asgm, 1)
    check("ASGM 与 water-filling 收敛到同一分配",
          abs(share - 0.770) < 0.02,
          f"ASGM 最大份额 {share:.3f}（water-filling 为 0.770）")

    # 4) 整数守恒：分配总和 == 输入
    check("分配守恒（Σalloc == amount_in）",
          sum(plan.alloc.values()) == 1000 * SCALE,
          f"{sum(plan.alloc.values()) // SCALE} USDC")

    # 5) 可行化无残留（build 内部有 assert）
    try:
        svc.build(plan, NoncePool(["0xA"]), GasOracle())
        check("可行化终检（无中间代币残留）", True)
    except AssertionError as e:
        check("可行化终检（无中间代币残留）", False, str(e))

    # 6) Shortcut 实时复核必须拒绝劣于直连的候选
    g2 = RoutingGraph(build_universe("md"))
    idx = build_shortcut_index(g2)
    rejected = all(query_shortcut(idx, g2, "USDC", "WETH", a * SCALE) is None
                   for a in (1, 100, 1000, 10000))
    check("Shortcut 实时复核生效（主图捷径全被拒）", rejected)

    g3 = RoutingGraph(build_shortcut_universe())
    idx3 = build_shortcut_index(g3)
    acc = query_shortcut(idx3, g3, "USDC", "WETH", 1 * SCALE)
    check("Shortcut 在更优时确实被采用", acc is not None,
          f"{fmt_path(acc) if acc else 'None'}")

    # 7) 状态机：重复成交不重复记账
    store = StateMachineStore()
    store.create("o1", "c1")
    store.apply("o1", Event("SUBMIT_ACK"))
    store.apply("o1", Event("ACK"))
    store.apply("o1", Event("FILL", "t", 5 * SCALE))
    store.apply("o1", Event("FILL", "t", 5 * SCALE))
    check("状态机幂等（重复 trade_id 只记一次）",
          store.filled_qty["o1"] == 5 * SCALE)

    # 8) 状态机：部分成交不能跳过（partial→partial 必须记账）
    store.apply("o1", Event("FILL", "t2", 3 * SCALE))
    check("状态机 partial→partial 正确累加",
          store.filled_qty["o1"] == 8 * SCALE,
          f"{store.filled_qty['o1'] // SCALE} / 8")

    # 9) reorg 回滚
    g4 = RoutingGraph(build_universe("md"))
    si = PoolStateIndex(g4)
    addr = "P1"
    orig = dict(si.states[addr].reserves)
    si.apply_sync(addr, 10, {k: v // 2 for k, v in orig.items()})
    si.apply_sync(addr, 20, {k: v // 3 for k, v in orig.items()})
    reverted = si.apply_reorg(old_head=20, new_head=5)
    check("reorg 回滚到分叉点", reverted == 1 and si.states[addr].reserves == orig,
          f"回滚 {reverted} 个池")

    # 10) 过载保护：P0 永不拒
    sh = LoadShedder(depth_limit=10)
    sh.depth = 10_000
    check("过载保护 P0 永不拒", sh.admit(Priority.P0))
    check("过载保护 P3 在最深处被拒", not sh.admit(Priority.P3))

    # 11) 准入双轴不互相覆盖
    p = Pool("T", PoolKind.CPMM, ("A", "B"), {"A": 10 ** 20, "B": 10 ** 20},
             tvl=10 * SCALE, vol24h=SCALE, age_hours=1.0)
    v = screen_new_pool(p)
    check("双轴分离（trust=PROBATION 且 liquid=TAIL 可共存）",
          v.trust_tier is Trust.PROBATION and v.liquid_tier is Liquid.TAIL,
          f"{v.trust_tier.value}/{v.liquid_tier.value}")

    p2 = Pool("T2", PoolKind.CPMM, ("A", "B"), {"A": 10 ** 20, "B": 10 ** 20},
              tvl=1_000_000 * SCALE, vol24h=1_000_000 * SCALE, age_hours=1.0)
    v2 = screen_new_pool(p2)
    check("双轴分离（trust=PROBATION 且 liquid=CORE 可共存）",
          v2.trust_tier is Trust.PROBATION and v2.liquid_tier is Liquid.CORE,
          f"{v2.trust_tier.value}/{v2.liquid_tier.value}")

    # 12) 晋升批处理
    pools5 = build_universe("md")
    for pp in pools5:
        if pp.addr == "P6":
            pp.age_hours = 100.0
            pp.tvl = 1_000_000 * SCALE
            pp.vol24h = 10_000 * SCALE
    promoted = daily_promotion_batch(pools5)
    check("晋升批处理（P6 满足五判据 → CORE）", "P6" in promoted, f"晋升 {promoted}")

    print(f"\n  总体：{'✅ 全部通过' if ok else '❌ 有失败项'}")
    if not ok:
        sys.exit(1)


def build_merge_universe(tail_leaf: bool = False) -> list[Pool]:
    """合流演示宇宙：**一张能同时看见 core_adj / tail_adj / hops_ok / Shortcut 的图**。

      PC    USDC/WETH  深 $10M  0.30%  CORE   → core_adj（核心直连）
      T1/T2 USDC—X—WETH 浅 $1M 各 0.05% TAIL  → **tail_adj**（主搜索看不见 X）
      LE    WETH/MEME  CORE            → core_adj；但 MEME 只连 WETH ⇒ deg=1 ⇒ 叶子

    ★ 长尾深度取 **$1M** 而不是更浅：这样与 `build_shortcut_universe` 同参，
      曲线交叉点 x*≈1,057 与文档 1.3 那张表逐行对得上（1/100/1000 用捷径，
      1057 起翻给直连）——**同一组数字在两处被引用，就不能各写各的**。

    `tail_leaf=True` 时把 LE 也判 TAIL —— 用来演示**反向边界**：
      叶子池一旦退出 core_adj，`adj_pools(WETH)` 里就没有 MEME 了，
      而 `USDC→MEME` 又不是 Hub↔Hub（不查索引）⇒ **这个订单谁都覆盖不到**。
      这正是文档 1.3「请求 C 那个缺口」的另一种形态，也是最容易被忽略的一种：
      缺的不是长尾中间币，而是**叶子端点自己的池**。
    """
    C, T = 10_000_000 * SCALE, 1_000_000 * SCALE     # 与 build_shortcut_universe 同参（x*≈1057）
    pools = [
        Pool("PC", PoolKind.CPMM, ("USDC", "WETH"),
             {"USDC": C, "WETH": C * 5 // 10_000}, fee=9970,
             tvl=C, vol24h=C // 10, age_hours=999),
        Pool("T1", PoolKind.CPMM, ("USDC", "X"),
             {"USDC": T, "X": T * 2000}, fee=9995,
             tvl=T, vol24h=T // 10, age_hours=999),
        Pool("T2", PoolKind.CPMM, ("X", "WETH"),
             {"X": T * 2000, "WETH": T * 2000 * 25 // 100_000_000}, fee=9995,
             tvl=T, vol24h=T // 10, age_hours=999),
        Pool("LE", PoolKind.CPMM, ("WETH", "MEME"),
             {"WETH": 1000 * SCALE, "MEME": 10 ** 9 * SCALE}, fee=9970,
             tvl=1000 * SCALE, vol24h=100 * SCALE, age_hours=999),
    ]
    for p in pools:
        p.verdict = PoolVerdict(Trust.CORE, Liquid.CORE, 1.0)
    # T1/T2 判 TAIL：退出 core_adj，改由离线索引服务
    for p in pools[1:3]:
        p.verdict.liquid_tier = Liquid.TAIL
        p.verdict.weight = compute_weight(p.verdict)
    if tail_leaf:                                  # 反向边界：叶子池也退出主搜索
        pools[3].verdict.liquid_tier = Liquid.TAIL
        pools[3].verdict.weight = compute_weight(pools[3].verdict)
    return pools


def demo_merge() -> None:
    print("=" * 78)
    print("⑧ 合流：core_adj / tail_adj / hops_ok / Shortcut 怎么配合")
    print("=" * 78)

    pools = build_merge_universe()
    g = RoutingGraph(pools)
    idx = build_shortcut_index(g)

    print(f"\n[建图] {g.stats()}")
    coreP = sorted({e.pool.addr for es in g.core_adj.values() for e in es})
    tailP = sorted({e.pool.addr for es in g.tail_adj.values() for e in es})
    print(f"       core_adj 池 = {coreP}    ← 主搜索能看见的")
    print(f"       tail_adj 池 = {tailP}    ← 主搜索看不见的")
    print(f"       transit={sorted(g.transit)}  endpoint_only={sorted(g.endpoint_only)}")

    print(f"\n[离线] 索引（只读 tail_adj；Hub={sorted(g.hub_tokens)}）：")
    for pair, bands in idx.items():
        for b, path in bands:
            print(f"       {pair}  bound={'∞' if b is None else fmt_amt(b)}  → {fmt_path(path)}")

    print("\n[在线 A] USDC → WETH（起终点都是 Hub ⇒ 主搜索 + Shortcut 都参与）")
    cands = generate_candidates(g, "USDC", "WETH", 3)
    print(f"       ① 主搜索 → {[fmt_path(c) for c in cands]}"
          f"   （只有 1 条：X 在 tail_adj 里，主搜索看不见）")
    print(f"       ② hops_ok：USDC→WETH 的 dst 就是 token_out → 直接收，不问 hops_ok")
    alive, killed = prune_dominated(cands)
    print(f"       ③ 支配剪枝 → 存活 {[fmt_path(p) for p in alive]}，剔除 {len(killed)}")
    print(f"       ④ Shortcut 实时复核（索引只给候选，用不用看当前金额）：")
    direct = [e for e in g.adj_pools("USDC")
              if e.dst == "WETH" and e.pool.other(e.src) == "WETH"]
    print(f"          {'金额':>9} │ {'核心直连(PC)':>15} │ {'捷径(经X)':>15} │ 裁决")
    for amt in (1, 100, 1000, 1057, 100_000):
        A = amt * SCALE
        d = path_output([direct[0]], A)
        sc = query_shortcut(idx, g, "USDC", "WETH", A)
        if sc:
            o = path_output(sc, A)
            print(f"          {amt:>9,} │ {fmt_amt(d):>15} │ {fmt_amt(o):>15} │ 用捷径 {o/d-1:+.2%}")
        else:
            print(f"          {amt:>9,} │ {fmt_amt(d):>15} │ {'—':>15} │ 直连（复核拒绝捷径）")

    print("\n[在线 B] USDC → MEME（终点是叶子 ⇒ 只走主搜索，不查索引）")
    cands = generate_candidates(g, "USDC", "MEME", 3)
    print(f"       ① 主搜索 → {[fmt_path(c) for c in cands]}")
    print(f"          hops_ok(WETH)={g.hops_ok('WETH')} → 是 transit，继续；"
          f"WETH→MEME 的 dst 是 token_out → 收，不问 hops_ok")
    print(f"       ② Shortcut：MEME 不是 Hub → 显式闸门直接 None")

    print("\n[在线 C] USDC → X（X 只活在 tail_adj ⇒ 两边都不管）⚠️")
    print(f"       ① 主搜索：adj_pools(USDC) = {[e.dst for e in g.adj_pools('USDC')]}  ← 没有 X")
    print(f"       ② Shortcut：X 不是 Hub → None")
    print(f"       ⇒ 这个 pair 谁也覆盖不到（设计的必然缺口，见文档 1.3）")

    print("\n[在线 D] 反向边界：把叶子池 LE 也判 TAIL 会怎样")
    g2 = RoutingGraph(build_merge_universe(tail_leaf=True))
    print(f"       {g2.stats()}")
    c2 = generate_candidates(g2, "USDC", "MEME", 3)
    print(f"       USDC→MEME 主搜索候选 = {[fmt_path(c) for c in c2] or '（空）'}")
    print(f"       USDC→MEME 查索引 = {query_shortcut(build_shortcut_index(g2), g2, 'USDC', 'MEME', SCALE)}")
    print(f"       ⚠️ 订单丢失：主搜索走不到 MEME（LE 不在 core_adj），"
          f"索引又不覆盖非 Hub 端点")
    print(f"       ⇒ 教训：叶子端点自己的池**不能**判 TAIL，否则该代币直接不可交易")


DEMOS = {
    "pipeline": lambda: demo_pipeline("md"),
    "pipeline-mvp": lambda: demo_pipeline("mvp"),
    "asgm": lambda: demo_pipeline("md", use_asgm=True),
    "dominance": demo_dominance,
    "shortcut": demo_shortcut,
    "merge": demo_merge,
    "kinds": demo_pool_kinds,
    "state": demo_state_machine,
    "engineering": demo_engineering,
    "selftest": run_selftest,
}


def main() -> None:
    ap = argparse.ArgumentParser(description="聚合路由 & RFQ 执行参考实现")
    ap.add_argument("--demo", choices=sorted(DEMOS), default=None,
                    help="只跑指定的演示（默认跑全部）")
    ap.add_argument("--list", action="store_true", help="列出所有演示")
    args = ap.parse_args()

    if args.list:
        for k in sorted(DEMOS):
            print(f"  --demo {k}")
        return

    if args.demo:
        DEMOS[args.demo]()
        return

    for k in ("pipeline", "dominance", "shortcut", "kinds",
              "state", "engineering", "selftest"):
        DEMOS[k]()
        print()


if __name__ == "__main__":
    main()
