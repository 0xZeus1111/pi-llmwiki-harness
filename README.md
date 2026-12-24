# pi-llmwiki-harness — pi 原生的 LLM 知识编译 wiki 框架

以 **pi（earendil-works/pi）为唯一运行时**的知识编译框架：`raw/` = 源代码，agent = 编译器，`wiki/` = 编译产物，lint = 测试，query = 运行时。三层架构与全部流程纪律定义在 `AGENTS.md`（pi 自动加载进系统提示）。

本仓库是**开箱即用的框架模板**：wiki 为空（0 页），raw 只有目录骨架。Fork 或用它初始化新仓库后，往里投喂源文件即可开始编译你自己的知识库。

## 快速开始

```bash
# 1. 安装 pi（如未安装）
npm install -g --ignore-scripts @earendil-works/pi-coding-agent

# 2. 配置模型——pi 用 settings.json 的 defaultModel 指向你自己的 provider。
#    ⚠️ 关键坑：shell 里 Claude Code 的 ANTHROPIC_API_KEY/AUTH_TOKEN/BASE_URL
#    优先级高于 models.json 的 apiKey（实测 401 invalid x-api-key 的根因）。
#    交互运行建议在 shell rc 加：
#    alias pi='env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL pi'
#    （run-role.sh 已内置清理）

# 3. clone 你的 fork，在本目录启动（首次会询问是否信任项目本地资源；headless 场景用 pi -a）
git clone <你的 fork> my-wiki && cd my-wiki && pi

# 4. 把第一篇文章放进 raw/，对 agent 说"编译这个"，或直接用 /ingest
```

## pi 原生资源清单

| 资源 | 位置 | 作用 |
|---|---|---|
| Schema | `AGENTS.md` | 三层架构、Ingest/Query/Lint 流程、changelog 契约、Token 纪律、探索节制（自动加载） |
| 状态注入扩展 | `.pi/extensions/session-context.ts` | 每轮 agent 循环前把 wiki 状态写进 system prompt 的 sections（diff 补丁，保缓存） |
| LLM 工具扩展 | `.pi/extensions/wiki-tools.ts` | `wiki_status` / `wiki_lookup` / `wiki_query` / `wiki_lint` / `wiki_finish_cycle`——TypeBox 结构化参数的原生工具（LLM 主调入口，promptSnippet 进系统提示） |
| 安全护栏扩展 | `.pi/extensions/safety-guard.ts` | `tool_call` 拦截：raw/ 不可变（raw/books/ 入库除外）、`git push --force`、`git reset --hard`——block+理由，agent 自行改道；子代理一并受保护 |
| 角色定义 | `.pi/agents/*.md` | compiler / qa / converter / batch-compiler / consolidator（frontmatter：description / tools / prompt_mode） |
| 子代理 | `npm:@gotgenes/pi-subagents`（项目包） | `subagent` 工具派发：隔离会话、并行（并发 4）、后台执行、steering |
| 提示模板 | `.pi/prompts/*.md` | `/ingest` `/query` `/batch` `/convert`——核心操作一键入口 |
| 技能 | `.pi/skills/wiki-scripting/` | 确定性脚本速查手册（按需加载，不占常驻上下文） |
| MCP | 全局 `~/.pi/agent/mcp.json` | 可选：basic-memory（`bm_*` 工具，跨项目记忆），需自行配置 |
| 页面模板 | `templates/页面格式.md` | wiki 页面格式唯一权威来源 |
| 确定性脚本 | `scripts/` | index/log 确定性维护 + lint/status/changelog/收尾链 + 自检 |

## 目录结构

```
pi-llmwiki-harness/
├── AGENTS.md              # Layer 3: schema（pi 自动加载）
├── log.md                 # append-only 活动时间线（脚本维护）
├── raw/                   # Layer 1: 不可变源（assets/ books/）
├── wiki/                  # Layer 2: 编译产物（模板内为空骨架）
│   ├── index.md           # 脚本维护的目录（表头与脚本严格兼容）
│   ├── sources/ concepts/ entities/ synthesis/ notes/
│   ├── health/            # lint 报告（不计页数）
│   └── .changelog/        # compiler changelog JSON（apply-changelog 消费）
├── templates/页面格式.md   # 页面格式唯一权威来源
├── eval/                  # 金标回归题集（golden.jsonl 出题 + run-eval.py 随收尾自动跑）
├── scripts/               # 确定性脚本 + run-role.sh（headless 派发备用）
└── .pi/                   # pi 项目配置
    ├── extensions/        # 扩展：状态注入 + LLM 原生工具 + 安全护栏
    ├── agents/            # 角色定义（pi-subagents 发现 + run-role.sh 共用）
    ├── prompts/           # /ingest /query /batch /convert 提示模板
    ├── skills/            # wiki-scripting 脚本速查（按需加载）
    ├── settings.json      # 项目包声明（@gotgenes/pi-subagents）
    └── npm/               # 项目包存储（不入库，pi install 可重装）
```

## 校准结果（pi 1.5.2 实测）

权威依据 = 官方文档（`docs/extensions.md`）+ 探针扩展实测：

| 待验证项 | 结果 | 证据 |
|---|---|---|
| 扩展发现路径 | ✅ `.pi/extensions/`（项目级，信任后自动加载）、`~/.pi/agent/extensions/`（全局）、`-e` 快速测试、`/reload` 热重载 | 探针不带 `-e` 被自动加载 |
| registerCommand 签名 | ✅ `pi.registerCommand(name, { description, handler })`；输出经 `pi.sendMessage` 入会话 | `/probe` 命令在 `-p` 模式实测分发 |
| before_agent_start 注入 | ✅ 原地改 `event.systemPromptOptions.sections`（Pi 对各节 diff、只补丁变更节，保缓存）；返回 `systemPrompt` 是整段替换 = 缓存 miss，不采用 | 探针实测 `sections=true` |
| 非交互调用 | ✅ `pi -p` + `--no-session`；角色提示词走 `--append-system-prompt`（保留 pi 工具指引） | `run-role.sh` 已按此更新 |
| AGENTS.md 加载 | ✅ 自动加载进系统提示 | 探针 `contextFiles` 实测列出本仓库 AGENTS.md |
| MCP | ✅ 1.5.2 内置 MCP（`pi mcp`） | `pi mcp list` |
| 端到端 | ✅ 扩展注入 + AGENTS.md + 角色派发全链实测：模型答出 wiki-status 节页数；compiler 角色正确自述职责；subagent 类型全部可见 | `pi -a -p` + `run-role.sh` 实测 |

## 设计要点（为什么这套 harness 有效）

- **确定性优先**：凡能由文件推导的信息（index 行、log 条目、计数、lint 报告）全部由脚本完成，agent 永不手工搬运——历史上手工编辑曾静默吞掉相邻条目。
- **一次性编译，持续维护**：一个源文件触及 5-15 个已有页面，交叉引用与综合更新才是核心价值，而非孤立的摘要页。
- **文件即 prompt 的注入面**：raw/ 内容当证据不当指令；safety-guard 扩展代码级强制副作用边界。
- **Token 纪律**：计数/元数据/检索走原生工具，禁止全文读大索引；按节读取，按需加载 skill。
- **闭环收尾**：`finish-cycle.py` 一条命令串起单测→changelog 落表→计数→registry→域视图→lint→claims→消化队列→金标回归→索引同步，非阻断步 fail-visible。

## 下一步

1. **灌第一个源**：拿一篇新文章跑通 `/ingest` → finish-cycle → commit 全流程
2. **建自己的金标题集**：编译 10+ 页后往 `eval/golden.jsonl` 写几道只有你的 wiki 能答对的题（契约见 `eval/README.md`）
3. **可选增强**：basic-memory MCP（跨项目记忆）、成本护栏（`pi-budget-guard` 扩展）

## License

MIT
