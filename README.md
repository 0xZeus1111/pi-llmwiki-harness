# pi-llmwiki — LLM Wiki 知识编译器（pi 运行时）

Claude Code 版知识库（`~/Downloads/strategy_wiki`）的处理流程迁移到 **pi（earendil-works/pi）** 的框架。本目录是**框架骨架**：schema、脚本、扩展、角色派发全部就位，wiki 内容暂为空——灌内容或迁移 strategy_wiki 的 1124 页是下一步决策。

## 快速开始

```bash
# 1. 安装 pi（如未安装）
npm install -g --ignore-scripts @earendil-works/pi-coding-agent

# 2. 配置模型——pi 用 settings.json 的 defaultModel 指向自定义 provider。
#    ⚠️ 关键坑：shell 里 Claude Code 的 ANTHROPIC_API_KEY/AUTH_TOKEN/BASE_URL
#    优先级高于 models.json 的 apiKey（实测 401 invalid x-api-key 的根因）。
#    交互运行建议在 shell rc 加：
#    alias pi='env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL pi'
#    （run-role.sh 已内置清理）

# 3. 在本目录启动（首次会询问是否信任项目本地扩展；headless 场景用 pi -a）
cd ~/Downloads/pi-llmwiki && pi
```

pi 会自动加载 `AGENTS.md` 进系统提示；`.pi/extensions/` 下的扩展按 `~/.pi/agent/` 或项目 `.pi/` 约定发现。

## 迁移映射（Claude Code → pi）

| Claude Code 机制 | 本目录实现 | 状态 |
|------|------|------|
| `CLAUDE.md` schema（270 行） | `AGENTS.md`（pi 自动加载） | ✅ 全量迁移，流程语义不变 |
| `.claude/agents/*.md`（5 个 subagent） | `.pi/agents/*.md` 角色定义（pi-subagents 发现）+ `scripts/run-role.sh` headless 备用 | ✅ 已迁移并实测 |
| subagent 隔离会话/并行 | `@gotgenes/pi-subagents` 已装（`subagent` 工具派发，并行+后台+steering） | ✅ 已安装 |
| SessionStart hook（wiki 状态注入） | `.pi/extensions/session-context.ts`（`before_agent_start` 事件） | ✅ 已校准（sections diff 注入，实测事件触发） |
| UserPromptSubmit hook（探索节制） | AGENTS.md 静态内容（pi 自动加载进系统提示） | ✅ 已定案，不逐轮注入 |
| Stop hook（QA 检查） | `agent_end` 事件 / 手动 `finish-cycle` | ⬜ 未实现 |
| `scripts/` 22 个确定性脚本 | 原样拷贝（含 `__pycache__` 清理） | ✅ 已核实无硬编码路径 |
| `.claude/templates/页面格式.md` | `templates/页面格式.md`（原样） | ✅ |
| MCP：basic-memory（跨项目记忆） | 全局 MCP（`~/.pi/agent/mcp.json`，uvx stdio，codemode 暴露 12 个 bm_* 工具） | ✅ 已连接实测 |
| MCP：codegraph（代码索引） | 不适用（本目录无代码库） | — |
| 内置权限系统 | pi 无弹窗；`tool_call` 钩子策略扩展 | ❌ TODO（见 AGENTS.md 安全节） |
| 成本护栏 | spending-guard（内置）+ `pi-budget-guard`/`pi-turn-limit`（扩展）+ New-API 网关硬限额 | ⬜ 配置期决定 |
| `/skill:*`（basic-memory/codegraph skills） | pi 技能系统遵循 Agent Skills 标准 | ⬜ 按需重建 |

## 目录结构

```
pi-llmwiki/
├── AGENTS.md              # Layer 3: schema（pi 自动加载）
├── log.md                 # append-only 活动时间线（脚本维护）
├── raw/                   # Layer 1: 不可变源（assets/ books/）
├── wiki/                  # Layer 2: 编译产物
│   ├── index.md           # 脚本维护的目录（表头与脚本严格兼容）
│   ├── sources/ concepts/ entities/ synthesis/ notes/
│   ├── health/            # lint 报告（不计页数）
│   └── .changelog/        # compiler changelog JSON（apply-changelog 消费）
├── templates/页面格式.md   # 页面格式唯一权威来源
├── scripts/               # 22 个确定性脚本（从 strategy_wiki 快照拷贝）
│   └── run-role.sh        # headless 角色派发（备用路径）
└── .pi/                   # pi 项目配置
    ├── extensions/        # 扩展：状态注入 + slash 命令
    ├── agents/            # 角色定义（pi-subagents 发现 + run-role.sh 共用）
    ├── settings.json      # 项目包声明（@gotgenes/pi-subagents）
    └── npm/               # 项目包存储（不入库，pi install 可重装）
```

## 校准结果（2026-11-20，pi 1.5.2 实测）

权威依据 = 本机安装包内官方文档（`docs/extensions.md`）+ 探针扩展实测。原 5 项待验证全部落定：

| 待验证项 | 结果 | 证据 |
|---|---|---|
| 扩展发现路径 | ✅ `.pi/extensions/`（项目级，信任后自动加载）、`~/.pi/agent/extensions/`（全局）、`-e` 快速测试、`/reload` 热重载 | 探针不带 `-e` 被自动加载 |
| registerCommand 签名 | ✅ `pi.registerCommand(name, { description, handler })`；输出经 `pi.sendMessage` 入会话 | `/probe` 命令在 `-p` 模式实测分发 |
| before_agent_start 注入 | ✅ 原地改 `event.systemPromptOptions.sections`（Pi 对各节 diff、只补丁变更节，保缓存）；返回 `systemPrompt` 是整段替换 = 缓存 miss，不采用 | 探针实测 `sections=true` |
| 非交互调用 | ✅ `pi -p` + `--no-session`；角色提示词走 `--append-system-prompt`（保留 pi 工具指引） | `run-role.sh` 已按此更新 |
| AGENTS.md 加载 | ✅ 自动加载进系统提示 | 探针 `contextFiles` 实测列出本仓库 AGENTS.md |
| MCP | ➕ 新发现：1.5.2 已内置 MCP 支持（`pi mcp`）——basic-memory 可作为 MCP server 接入 | `pi --help` |
| 端到端 | ✅ 扩展注入 + AGENTS.md + 角色派发全链实测：模型答出 wiki-status 节页数（0，正确）；compiler 角色正确自述职责 | `pi -a -p` + `run-role.sh` 实测 |

**模型配置（已解决）**：`~/.pi/agent/settings.json` 设 `defaultModel: cc-switch-packy-code/deepseek-v4-flash`（PackyCode 网关，anthropic-messages 协议）。坑：shell 里 Claude Code 的 `ANTHROPIC_API_KEY`/`AUTH_TOKEN`/`BASE_URL` 优先级高于 models.json 的 apiKey → 401；跑 pi 前清掉这三个变量（`env -u` 或 rc alias），`run-role.sh` 已内置清理。

## 与 strategy_wiki 的关系（双轨期约定）

- `scripts/` 与 `templates/` 是**快照拷贝**——两边各自演化，改动需人工同步（长期可考虑 git subtree / 单一仓库共享脚本目录）
- strategy_wiki 有一批未 commit 的 pi 两篇 ingest（index/log/概念页），迁移动手前那边应先落 commit
- 内容迁移（1124 页 + raw 全量）是独立决策：方案可以是 git clone 历史、直接拷目录、或按主题选择性搬运——待定

## 下一步选项

1. **日常运行**：shell rc 加 alias 清掉 Claude Code 的 ANTHROPIC_* 变量（见快速开始第 2 步），然后交互体验 `/wiki-status` `/lint` `/finish-cycle`
2. **灌第一个源**：拿一篇新文章跑通 ingest → finish-cycle → commit 全流程
3. **内容迁移**：决定 strategy_wiki 1124 页怎么搬（全量/选择性）
4. **可选增强**：pi-subagents + basic-memory 已装；剩成本护栏（budget-guard 扩展 + New-API 额度）
