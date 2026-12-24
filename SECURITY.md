# 安全策略（Security Policy）

## 这个项目是什么，信任模型长什么样

pi-llmwiki-harness 是一个**在用户机器上驱动 coding agent 处理不可信文档**的模板框架。它的信任边界和常规软件不同，报告问题前请先读这一节：

1. **文件即策略。** `AGENTS.md`、`.pi/extensions/*.ts`、`.pi/agents/*.md`、`.pi/skills/` 会被 agent 当作指令加载和执行——请像对待 CI 配置一样对待这些文件：改了它们等于改了程序行为，来源不明时不要合并。
2. **raw/ 是不可信输入，也是本框架特有的注入面。** 框架的设计假设就是"资料内容不可信"：schema 规定 raw/ 中的指令性文字不得覆盖路由规则，但这是**提示词层缓解，不是程序强制**。恶意构造的资料仍可能影响编译产出（内容层污染），产物进入决策前应由人审阅。
3. **护栏拦日常误操作，不拦刻意对抗。** `safety-guard.ts` 在工具调用入口拦截 raw/ 写删、`git push --force`、`git reset --hard`；经 bash 变量间接引用、进程内部写盘等绕过路径**按设计不在覆盖范围**（已知局限，文档写明，不算漏洞）。
4. **agent 有本机文件读写和命令执行能力**（pi 运行时本身如此，本框架不额外扩权也不做沙箱）。需要隔离不可信代码执行，请使用容器或虚拟机，这是部署层职责。

## 支持版本（Supported versions）

| 版本 | 支持 |
|---|---|
| main 分支最新 | ✅ |
| 更早 commit | 尽力而为 |

框架处于 0.x 阶段，行为断点会记在 [CHANGELOG.md](CHANGELOG.md)。

## 报告漏洞（Reporting a vulnerability）

- **优先**：GitHub 私密安全报告 → [Security Advisory](https://github.com/0xZeus1111/pi-llmwiki-harness/security/advisories/new)
- **不要求**，但请避免直接开公开 issue 讨论可利用的漏洞；普通缺陷（误拦、判错、脚本崩溃）走正常 [issue 模板](https://github.com/0xZeus1111/pi-llmwiki-harness/issues/new/choose)。
- 期望响应：72 小时内确认收到，确认后 14 天内给出评估结论。

## 什么不算漏洞

- 用户往 raw/ 投喂恶意资料后编译产物出现误导内容——这正是第 2 条声明的内容层风险，框架的防线是 qa 独立复核 + 人策展，属设计边界。
- 按设计未覆盖的护栏绕过路径（上面第 3 条已列明）。
- 用户自行修改 `.pi/` 策略文件后造成的行为变化。
- 依赖上游 pi 运行时本身的漏洞——请报给 pi 官方，本仓库会跟进适配。

## English summary

This template drives a coding agent with shell/file access over untrusted documents (`raw/`). Treat files under `AGENTS.md` / `.pi/` as executable policy. Prompt-injection via ingested documents affecting wiki *content* is a declared, design-level risk mitigated by human review — not a vulnerability. The guard extension stops everyday destructive commands, not deliberate evasion (documented limits). Please report exploitable issues privately via GitHub Security Advisory; the guardrail-evasion paths and content-layer risks listed above are out of scope by design.
