# Changelog — 模板变更记录（append-only，最新在前）

> 用途：记录 fork 本模板的消费者升级时**需要知道的行为断点**（判定语义变化 / 新增闸门 / 新增文件），一行一条；过程性改动留在 git log。
> 纪律：新条目追加在上方；禁止改写或删除历史条目。1.24 之前的历史为发布整理时按 git log 回填，粒度以"消费者是否需要知道"为准。

## Unreleased

- 子代理两代包迁移（消费者可见断点）：`.pi/settings.json` 从 `npm:@gotgenes/pi-subagents@27.0.0` 改为 `npm:pi-subagents@0.91.0`（作者 nicobailon，需 Pi ≥1.2.0，钉版口径不变）。三个行为断点：① 角色文件 frontmatter `prompt_mode`→`systemPromptMode`，且 **`name` 为必填**——缺 `name`/`description` 的角色被静默跳过、不进任何诊断（实测最危险的坑）；② 派发默认后台（本回合要结果用 `subagent_wait`），前台子代理（`async: false`）不加载 ambient extensions，角色 `tools:` 声明的 `wiki_*` 会缺失；③ 工具面从单个 `subagent` 工具变九工具（subagent / agents / status / steer / resume / stop / wait / reply / workflow），`subagent_type` 参数废弃，改用 `{agent, task}` / `tasks[]` 扇出。fork 用户：本仓库已随迁 `.pi/agents/*.md`、`.pi/prompts/*`、AGENTS.md、run-role.sh；`.pi/npm/node_modules/@gotgenes/` 残留目录不删也不会被加载。README 同名包警示随迁改写（正确包名现即为 `pi-subagents`）。
- 安装防错（消费者可见）：`.pi/settings.json` 的 `@gotgenes/pi-subagents` 钉版到 `@27.0.0`（原先未钉，pi 自动装最新版会在未来版本抬高 host API 要求时静默破坏新装机）；README 快速开始补 pi 版本预检与报错对照——旧版 pi（<0.99）缺 `createCodemodeExtension` 导出，首运行会报 `Failed to load extension ... is not a function`，解法为升级 pi 至 ≥1.5.2。
- 安装防错补充：node 前置从「≥22」收紧为「≥22.19」（pi 0.75+ 硬要求，否则 `pi update --self` 被拒，旧 pi + 新包必现上述崩溃），README 补 nvm 用户升级 node 后需重装 pi 的说明；另标注 npm 上存在同名不同作者的 `pi-subagents` 包（非 `@gotgenes/` 作用域），手动 `npm i -g` 误装也会被 pi 加载并报同类错误，解法 `npm uninstall -g pi-subagents`。
- 开源装修：新增 CI（`.github/workflows/ci.yml`：shell 语法 / python 编译 / 空库冒烟 status+lint+eval / safety-guard 单测走 npm 安装布局）、issue/PR 模板、CONTRIBUTING、SECURITY、本文件。消费者无感（均为仓库治理文件，不进装机产物）。
- README 重写：定位改为「入库时编译，补 RAG 路线三个缺口」，补个人环境实测规模（1407 页）；新增英文版 `readme_en.md` 双向互链。无行为断点。
- GitHub About/Topics 更新（仓库设置，不在 git 内）。

## 0.3.0 - 2026-12-04

- 12-04 → 12-23 主开发线批量并入（消费者可见）：changelog `operations[]` 确定性操作重放——并行编译批次不再直接抢写共享概念/实体页；claims 证据锚结构化（`{file, lines, scope}`）+ apply 机检；consolidator 角色上线（SWS 孤岛回灌启用，其余阶段只报告不落盘）；draft 引用门槛（lint 机检 `draft_citation`，promote 只能人工拍板）；重编译触发器 `consolidation-queue.py` 接入收尾链；金标回归 eval/ 骨架接入收尾链；T2a 域内子索引 `scope-index.py` 与 `wiki/index-scopes/` 视图。
- 描述同步铁律落地（消费者可见）：改脚本行为必须同步 wiki-tools 工具描述 / skill 契约 / 角色文件，PR 模板沿用该清单。
- 新增 `scripts/run-selftest.sh`：safety-guard 单测固化为一条命令，finish-cycle 非阻断步骤自动跑；环境缺失按「结果未知」fail-visible 呈报，不当通过。

## 0.2.0 - 2026-11-21

- MCP 依赖迁移到 pi 原生全局扩展工具（`bm_*` / `codegraph_*` 直调，省 context）——消费者若沿用旧 MCP 配置需改为安装对应全局扩展，功能等价。
- 角色定义整改：batch-compiler 委派契约修复（subagent 递归护栏：batch 编译清单回流 coordinator 逐个派发 compiler）；converter 死占位符修复。
- AGENTS.md schema 瘦身与一致性修复；意图路由并入 schema。

## 0.1.0 - 2026-11-20

- 框架迁移 pi 运行时初版：三层架构（raw/wiki/schema）、Ingest/Query/Lint/Batch/Convert 流程。
- pi 原生化：wiki 五个核心操作注册为原生 LLM 工具（`wiki_status` / `wiki_lookup` / `wiki_query` / `wiki_lint` / `wiki_finish_cycle`）；删除与原生工具重复的 slash 命令扩展。
- `safety-guard.ts` 落地：raw/ 写删（books/ 入库白名单除外）、`git push --force`、`git reset --hard` 工具调用级拦截，主会话与子代理一并生效。
- 角色系统：compiler / qa / converter / batch-compiler 定义迁移至 `.pi/agents/*.md`（pi-subagents 发现 + run-role.sh headless 共用）。
- 确定性脚本层：finish-cycle 收尾链、apply-changelog、wiki-status、wiki-lint（含降噪基线）。

## scaffold - 2026-11-20

- 仓库初始化：LLM wiki 编译流程从既有个人环境迁入 pi 运行时。
