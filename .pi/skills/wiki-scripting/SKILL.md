---
name: wiki-scripting
description: LLM Wiki 确定性脚本速查手册。跑编译收尾、查页面元数据、健康检查、changelog 契约细节、PDF 预览、公开导出时查阅——避免试错拼命令。凡能由文件推导的信息不让 agent 手工搬运。
---

# wiki-scripting：确定性脚本速查

原则：index/log 只由脚本维护，任何人不手工 Edit；页面计数以 `wiki-status.py` 为机器口径，任何人不得自实现扫描。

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
| `sed -n '1,17p' wiki/index.md` | 只读概要段（**禁止全文 read index.md**） |
| `grep "^## \[" log.md \| tail -10` | 最近活动 |

## 编译收尾（coordinator 一条命令）

| 命令 | 用途 |
|---|---|
| `python3 scripts/finish-cycle.py --lint --shrink` | 全包收尾：check-append-compliance → apply-changelog --all → wiki-status → check-sources-shrink → wiki-lint |
| `python3 scripts/apply-changelog.py` | 单独消费 pending changelog（一般不单独跑，走 finish-cycle） |
| `python3 scripts/check-append-compliance.py` | 校验声明的纯追加页相对 HEAD 只增不改（删行 > 3 = 整页重写信号，违规中止收尾） |

### changelog 契约要点

- 路径 `wiki/.changelog/<slug>.json`；apply-changelog 消费后归档到 `processed/`
- `append_only_updates` 数组：声明为**纯追加**的已有页——只经 `append-to` / `add-source` / `add-link` 追加
- 改了「张力与缺口」「相关」**既有行**的页面不得声明纯追加
- 声明了却大改 = finish-cycle 中止；处置：修页面补 append，或从声明中撤掉该 slug

## 按需工具

| 脚本 | 用途 |
|---|---|
| `bash scripts/pdf2md.sh <in.pdf>` | PDF T1 快速预览（产出带 `preview: true` 的 md，先评估再决定入库） |
| `python3 scripts/source-skeleton.py` | 生成源摘要页骨架 |
| `python3 scripts/check-source-density.py` | 源页信息密度检查 |
| `python3 scripts/check-stale-annotations.py` | 过时标注检查（review_after 等） |
| `python3 scripts/wiki-relink.py` | 断链重指 |
| `python3 scripts/remove-source.py` | 下架源及其在 index/log 的派生行 |
| `bash scripts/export-public.sh` | 导出公开版（剥 `<!-- PRIVATE -->` 段、薪资/股权/本地路径） |
| `python3 scripts/index-add-source.py` | 从 source 页 frontmatter 推导 index 表行（幂等） |
| `python3 scripts/log-append.py` | 带时间戳确定性 append log 条目 |
| `python3 scripts/wiki-lint.py` | 全量健康检查，报告落盘 `wiki/health/` |
