---
name: wiki-scripting
description: LLM Wiki 确定性脚本/工具契约唯一权威。跑编译收尾、页面更新、元数据检索、健康检查、changelog 契约、PDF 预览、公开导出时查阅——避免试错拼命令。凡能由文件推导的信息不让 agent 手工搬运。
---

# wiki-scripting：确定性脚本契约（唯一权威）

> **分层权威**：`AGENTS.md` = 意图路由与硬纪律；`templates/页面格式.md` = 页面格式；**本文件 = 脚本/工具命令契约**。角色定义（.pi/agents/*.md）只引命令名不复述参数；发现矛盾以脚本实际行为为准并回报 coordinator 修文档。命令改动只改这里，同步改角色文件的 `contracts_synced` 日期。
> contracts_synced: 2026-12-21（finish-cycle 十二步链：新增 safety-guard 单测步骤；claims/eval 执行失败/解析异常改为 fail-visible 呈报；--update-baseline 重写时计数可见+指审计面）；前次 2026-12-15（scope-index 新增域摘要注入：wiki/index-scopes/域摘要/<域>.md）、2026-12-09（收编密度判定/`--desc-file`/`valid_until`/operation 合法值；hub 判据改逐字对齐脚本）

## 核心判断（1 行）

**凡能由文件推导的信息，不让 agent 手工搬运。** index/log 由脚本落表、页面计数以脚本为唯一口径——你只负责知道调哪个命令，不自己实现、不手工替代。

## 禁区（先读，防错）

- ❌ 禁止手工 Edit `wiki/index.md` / `log.md`——index 行与 log 条目由脚本确定性落表（历史上手工 Edit 曾吞掉相邻条目）
- ❌ 禁止自实现页面扫描逻辑——计数与未编译源清单以 `python3 scripts/wiki-status.py --json` 为唯一机器口径
- ❌ 禁止全文 read `wiki/index.md`——计数用 `wiki_status`，单页元数据用 `wiki_lookup`，概要用 `sed -n '1,17p'`
- ❌ changelog 声明 `append_only_updates` 却大改（删行 > 3）= finish-cycle 中止——改过「张力与缺口」「相关」既有行的页面不得声明纯追加
- ❌ 编译收尾只调一次 `wiki_finish_cycle`（或 finish-cycle.py），不单独手拼各步骤

## pi 原生工具（优先入口）

五个核心操作已注册为 LLM 原生工具（`.pi/extensions/wiki-tools.ts`），优先用工具；下表脚本为权威回退：

| 工具 | 等价脚本 |
|---|---|
| `wiki_status` | `wiki-status.py` |
| `wiki_lookup <slug>` | `wiki-registry.py lookup` |
| `wiki_query <keywords>` | `wiki-registry.py query` |
| `wiki_lint` | `wiki-lint.py` |
| `wiki_finish_cycle [flags]` | `finish-cycle.py [--lint --shrink]` |

## 状态与检索

| 命令 | 用途 |
|---|---|
| `python3 scripts/wiki-status.py` | 页面计数 + 未编译 raw（人读）；`--json` 机器口径 |
| `python3 scripts/wiki-registry.py lookup <slug>` | 单页元数据（frontmatter / wikilinks / summary） |
| `python3 scripts/wiki-registry.py query "<关键词>"` | 按标签/关键词检索相关页（Query 定位第一步） |
| `python3 scripts/wiki-registry.py lookup <slug1> <slug2> ...` | 批量拿多页元数据（输出 JSON 数组）——**不要逐个调 wiki_lookup 工具**；frontmatter `aliases` 旧名可命中 |
| `basic-memory grep "<kw>" --semantic --project pi-llmwiki --page-size 15` | 语义近邻回退（subagent 无 bm_* 工具时的通道；实测可用；旧项目名 strategy-wiki 已不存在） |
| `sed -n '1,17p' wiki/index.md` | 只读概要段（**禁止全文 read index.md**） |
| `grep "^## \[" log.md \| tail -10` | 最近活动 |

## 编译收尾（coordinator 一条命令）

| 命令 | 用途 |
|---|---|
| `python3 scripts/finish-cycle.py --lint --shrink` | 全包收尾（十二步）：run-selftest（safety-guard 单测，非阻断但 FAIL/环境缺失 fail-visible）→ check-append-compliance → apply-changelog --all → wiki-status → registry build → scope-index（T2a 域内视图，非阻断）→ check-sources-shrink → wiki-lint → claims-check（含 T1 时间判据，非阻断；执行失败/解析异常 fail-visible）→ consolidation-queue（--lint 时，非阻断：孤儿/占位超阈值→落盘待消化清单）→ run-eval（金标回归，非阻断：MISS 提示复核；执行失败 fail-visible）→ bm reindex |
| `python3 scripts/wiki-lint.py --update-baseline` | 把当前全部问题写入 `wiki/health/.baseline.json` 标为已复核存量；之后报告只计 🆕 新增（修完一批跑一次）。降噪属证据面动作：finish-cycle 重写时会计数可见呈报，审计面 `git diff wiki/health/.baseline.json` |
| `basic-memory status` / `bm_search(mode=semantic)` | wiki/ 全目录已被 bm 项目索引，语义检索直接复用 bm，不自建第二套向量索引。注：首次 reindex 会给缺 permalink 的页补 `permalink:`（一次性 frontmatter 回填，批量 git 改动属正常），之后只动增量页；收尾后及时 commit 可避免 append-compliance 误判 |
| `python3 scripts/apply-changelog.py` | 单独消费 pending changelog（一般不单独跑，走 finish-cycle） |
| `python3 scripts/check-append-compliance.py` | 校验声明的纯追加页相对 HEAD 只增不改（删行 > 3 = 整页重写信号，违规中止收尾） |
| `bash scripts/run-selftest.sh` | safety-guard `blockReasonForBash` 回归单测唯一入口（自动取最新 pi 安装的 node_modules，隔离目录跑）；finish-cycle 步骤 0 自动带跑。环境缺失以 E_SELFTEST_* 非零退出=fail-visible，不当通过 |

### changelog 契约（完整 schema，compiler 每次 ingest 末尾写 `wiki/.changelog/<slug>.json`）

```json
{
  "operation": "ingest",   // 见下方要点「operation 合法值」
  "theme": "编译某系列两篇",
  "description": "一句话描述",
  "when": "2026-11-20 15:31",
  "added_sources": ["slug1", "slug2"],
  "added_concepts": [{"slug": "概念名", "summary": "一句话", "confidence": "low", "source_count": 1}],
  "added_entities": [{"slug": "实体名", "type": "tool", "summary": "一句话"}],
  "modified_pages": ["concept-a", "entity-b"],
  "added_syntheses": [{"slug": "综合页名", "summary": "一句话结论"}],
  "claims": [{"claim": "带方向性的核心主张", "type": "causal|comparative|numeric|attribution", "evidence": {"file": "raw/xxx.md 或 wiki/...", "lines": "12-18", "quote": "原文片段"}, "page": "可选，默认首个 added_source"}],
  "operations": [
    {"op": "add-source", "page": "concepts/X", "sources": ["s1"], "force": false},
    {"op": "append-to", "page": "concepts/X", "section": "外部观点", "file": "wiki/.changelog/payloads/<slug>/01.md"},
    {"op": "add-link", "page": "concepts/X", "target": "Y", "comment": "可选"},
    {"op": "touch", "page": "concepts/X"}
  ],
  "append_only_updates": ["concept-a"]
}
```

要点：

- **`added_sources` 是必填键**（apply-changelog REQUIRED 校验）：无新增 source 页的操作（如 `query → synthesis`）也要传空数组 `[]`，缺键即中止收尾
- `operation` 合法值：`ingest` / `query` / `lint` / `batch` / `update` / `consolidate` / `"query → synthesis"`（apply-changelog 透传给 log-append 的 operation 位，不校验枚举；新增值须同步本行与 apply-changelog.py 注释）
- 路径 `wiki/.changelog/<slug>.json`；apply-changelog 消费后归档到 `processed/`（`payloads/<slug>/` 随迁）
- `operations` 数组：**对已有页的确定性更新不直接执行，声明后由 apply-changelog 在收尾时串行重放**（复用 wiki-update.py 四原语，幂等，重跑安全）。四个 op 名与参数同「页面更新命令」节；失败即中止该 changelog 且不归档（修复后重跑幂等）。op 触及的页自动进 log 涉及页面，**无需重复写进 modified_pages**；重放只增不改，天然满足纯追加语义、**不必**再声明进 `append_only_updates`（同一页若另有直接 edit，那条声明照旧）
- `claims` 数组：compiler Step 3「反述自校」的产出（方向性主张：因果/比较/数值/归属）；apply-changelog 落盘到 `wiki/.claims/<slug>.jsonl`（追加式，带 `_ts`），由 claims-check.py 机检（已落地 2026-12-04，finish-cycle 非阻断步骤）——编译时不写 = 该源永远没有可机检的主张登记
- `claims[].evidence` 证据锚：`file`（raw 或 wiki 页路径）+ `lines`（行区间，供一键跳查）+ `quote`（≤80 字原文片段，apply 时空白归一比对，寻不回报 claims-warn 软失败不阻断）。旧式字符串仍兼容但会被提醒
- `claims[].valid_until`（可选，`YYYY-MM-DD`）：时效性主张（价格/政策/版本/审计结论类）填写；claims-check 据此区分过期取代 vs 真矛盾（2026-12-04d）
- `added_syntheses`：新增 synthesis 页注册 index Synthesis 表（行格式 `| [[slug]] | summary | 日期 |`）；query 后 filed back 的 changelog 也用此字段
- `append_only_updates` 数组：声明为**纯追加**的已有页——只经 `append-to` / `add-source` / `add-link` 追加
- 改了「张力与缺口」「相关」**既有行**的页面不得声明纯追加
- 声明了却大改 = finish-cycle 中止；处置：修页面补 append，或从声明中撤掉该 slug

## 页面更新命令（wiki-update.py 四原语；共享页更新首选 changelog `operations` 声明）

```bash
python3 scripts/wiki-update.py touch <slug>                      # 更新 updated 日期
python3 scripts/wiki-update.py add-source <slug> <s1> [<s2> ...] # 批量追加 source 引用（禁替换；校验 wiki/sources/ 存在，概念/实体名误传直接拒，--force 跳过）
python3 scripts/wiki-update.py add-link <slug> <target>           # 追加 wikilink
python3 scripts/wiki-update.py append-to <slug> <节名> <内容文件> # 追加到节尾（查重+自动 touch+自动清节内字面占位句），纯追加节零读完成
```

直接调用适用于 coordinator 单次串行修复；**subagent 编译/回灌中改已有概念/实体页一律走 `operations` 声明**（收尾串行重放，消除并行抢写）。

## 编译机械预检（compiler Step 0 / 源页写后各跑一次）

```bash
python3 scripts/compiler-preflight.py <raw路径> --json                              # 盘点硬资产（代码块/表/公式/示例）
python3 scripts/compiler-preflight.py <raw路径> --source-page <source页> --json    # 对比产出缺口，有缺口必须补齐再继续
```

## 按节读取模式（token 关键约束）

```bash
sed -n '/^## 外部观点/,/^## 张力/p' wiki/concepts/<slug>.md   # 只读目标节
sed -n '1,20p' wiki/concepts/<slug>.md                      # 定义节/头部
grep -n "关键词" wiki/sources/<slug>.md                       # 数据点互证，禁 read 全文
python3 scripts/wiki-lint.py --summary                        # 快速状态（含 🆕 新增 vs 基线）
```

## 按需工具

| 脚本 | 用途 |
|---|---|
| `bash scripts/pdf2md.sh <in.pdf>` | PDF T1 快速预览（产出带 `preview: true` 的 md，先评估再决定入库） |
| `python3 scripts/source-skeleton.py` | 生成源摘要页骨架 |
| `python3 scripts/check-source-density.py --source-page <源页.md> --raw <raw.md>` | 源页压缩判定（唯一阈值权威）：三信号 `line_ratio`（**≥1 硬判据=未压缩须返工**）、`fence_parity`（代码资产一致）、`verbatim_ratio`（**>0.6 散文近逐字搬运**，需抽查论证链）；退出码 0=达标 / 1=返工 / 2=参数错。判定规则只写在这里，角色文件引本行不复述数值 |
| `python3 scripts/check-stale-annotations.py` | 过时标注检查（review_after 等） |
| `python3 scripts/wiki-relink.py` | 断链重指 |
| `python3 scripts/remove-source.py` | 下架源及其在 index/log 的派生行 |
| `bash scripts/export-public.sh` | 导出公开版（剥 `<!-- PRIVATE -->` 段、薪资/股权/本地路径） |
| `python3 scripts/index-add-source.py` | 从页 frontmatter 推导 index 表行并注册（幂等；`--section source|notes|concept|project|decision`；notes 节搜索范围含 wiki/notes/ 与 wiki/observations/，2026-12-15；project/decision 表节缺失自动建节。apply-changelog 对 operations 触及的 projects//decisions/ 页自动补注册，2026-12-04 注册盲区闭环） |
| `python3 scripts/backfill-concept-sources.py` | 概念页 sources 空值回填（源页 wikilinks 反推；`--dry-run` 预览，落盘走 add-source） |
| `python3 scripts/log-append.py <operation> <theme> [--desc D \| --desc-file F] [--pages P \| --pages-file F] [--when "YYYY-MM-DD HH:MM"]` | 带时间戳确定性 append log 条目（长文本走 `--desc-file` 避免 shell 转义） |
| `python3 scripts/wiki-lint.py` | 全量健康检查，报告落盘 `wiki/health/`（矛盾检测已遮蔽代码段 mask_code，2026-12-04） |
| `python3 scripts/claims-check.py [--json --strict]` | .claims 证据锚机检 + T1 时间判据（B 阶段 2026-12-04）：file/lines/quote/page 四项完好性，口径同 apply-changelog；2026-12-04d 增 valid_until 过期/冲突候选/时序取代；finish-cycle 自动带跑 |
| `python3 scripts/scope-index.py [--domain X]` | 域内子索引（T2a）：tag 命中 + inbound 继承两跳归域，生成 wiki/index-scopes/ 域视图+README（域数随 DOMAINS 演进）；若存在 wiki/index-scopes/域摘要/<域>.md 则注入视图头部「## 域摘要」节（consolidator 维护，重生成不覆盖）；README 尾「词表健康」节=域漂移探测器：高频 tag 零共现∧无桥接∧非同义→拆域信号；未归域 tag 聚集≥8→新域候选；调域人工拍板；finish-cycle 2d 自动重建 |
| `python3 scripts/consolidation-queue.py [--json]` | **消化队列自动触发**（D 触发器）：比对最近两份 health 报告 stats，占位 ▲≥10 / 孤儿 ▲≥5 / 孤儿存量≥30 任一超出 → 落盘 `wiki/health/consolidation-queue.md`（source 孤岛优先，首批≤10）；2026-12-04e 增 **hub 覆盖检查**：目录型 hub（synthesis 且名字含 索引/全景/总览/全览/盘点/目录/图谱/导读，且出站 ≥8 其中 ≥50% 指向源/笔记/项目/决策页——逐字对齐 consolidation-queue.py 实现，compiler.md 同此口径）与孤岛 tag 宽松相交→行内 🗂 入集建议；未被覆盖 tag 聚集≥5→「建 hub 候选」节转人工；finish-cycle --lint 自动带跑，恒不阻断 |
| draft 门槛（status 字段，2026-12-04c） | 口径见 templates/页面格式.md「全局约定：draft 门槛」：notes/ 缺省 draft，其余缺省 promoted；lint 报 `draft_citation`（编译产物 sources: 含 draft 页）；stats 新增 `orphans`/`draft_pages`/`draft_citations` 三键；promote 动作只能人工做 |
