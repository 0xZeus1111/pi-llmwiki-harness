# pi LLM Wiki Harness —— 让 agent 把资料编译成 wiki 的框架

简体中文 | **[English](readme_en.md)**

[![CI](https://github.com/0xZeus1111/pi-llmwiki-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/0xZeus1111/pi-llmwiki-harness/actions/workflows/ci.yml)
[![pi ≥1.5.2](https://img.shields.io/badge/pi--ver-%E2%89%A51.5.2-blue)](https://github.com/earendil-works/pi)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow)](LICENSE)

## 它解决什么问题

现在多数个人知识库产品采用 RAG 方案：把文档切成小块、转成向量，提问时检索出最相似的几块喂给模型。这个方案解决了"找到相关内容"，但留下三个问题：

1. **模型每次提问都要现场拼接。** 检索返回的是片段，用户问一个跨文档的问题时，模型要从片段里拼出完整答案。拼得好不好每次不一样，同一个问题下次还要重拼。
2. **问答结果不保留。** 答案问完就没了，知识库里始终是散块，不会因为用得多而积累下整理好的结论。
3. **入库时没有检查。** 错误内容、矛盾内容、重复内容都能进库。库越大，检索出来的东西越不可信。

这个框架把整理知识的时机从"提问时"挪到"入库时"：每进来一份新资料，agent 读一遍，把它加工成结构化的 wiki 页面并持续维护。之后检索的对象是这些加工好的页面——完整、互相链接、经过检查；原文仍然保留，作为出处备查。

## 方案：三层架构

```
raw/（原始资料，不允许修改）
   ↓ agent 按 AGENTS.md 定义的规则编译
wiki/（加工好的页面）
   ↓
检索、回答提问
```

wiki 里的页面分四类：

- **源摘要页**：每份原文对应一页，保留原文的完整论证和其中的代码、表格等技术内容，读者不看原文也能理解；
- **概念页**：跨资料的主题页，多份资料写进同一页；
- **实体页**：人物、工具、项目、组织；
- **综合分析页**：从用户提问里沉淀下来的比较和结论。

每进来一份新资料，编译的不只是它自己的摘要页，还包括所有相关的概念页和实体页——一份资料通常要更新 5 到 15 个已有页面：补链接、补内容、发现和已有页面的矛盾并写出来。

这套流程已经在我的个人环境里长期运行，目前库存 1407 页：其中源摘要页 558、概念页 347、实体页 163、综合分析页 112，其余为工作笔记等页面；内容是金融科技、后端架构、AI 工程三个方向。本仓库是这套框架的起始模板，wiki 是空骨架。

## 五个关键特点

### 1. 每个有价值的提问都会积累下来

RAG 流程里，提问结束什么都没留下。这套流程里，agent 回答完一个有价值的问题后，会建议把答案存成一个综合分析页；下次同类问题可以直接在上次的结论上继续回答，不用从头拼。

### 2. 质量检查由程序做，不靠模型自觉

wiki 的健康状况由一组 Python 脚本机械检查，报告落盘存档：有没有指向不存在页面的死链接，有没有没人链接的孤立页面，有没有标注了但没解决的矛盾，有没有原文还没编译，有没有页面格式不符合模板。写页面的角色和检查页面的角色是分开的两个子代理（compiler 写，qa 判），写的人不参与判合格。另外有一套人工编写的回归题集（`eval/golden.jsonl`）：每批编译之后自动跑一遍，检查"以前答得出的问题现在还能不能找到答案页"，防止库变大之后质量下降。这套做法把"知识库质量"从主观感受变成可以复查的数字。

### 3. 结论都带出处，置信度写明白

回答里的关键论断必须附上来源页面的链接；只有一份资料支持的结论，当场标"低置信度"。概念页里"其他资料的观点"和"你自己的实践"分开放在两个小节，避免别人的观点混进你自己的判断。做投资研究、尽职调查类知识库的人会直接需要这两条规则。

### 4. agent 每次读取的内容量稳定

库大了以后，agent 最常见的失败方式是不加节制地读大文件，把上下文塞满、成本失控。这套框架硬性规定：禁止全文读索引文件；查一个页面先只读它的元数据，需要哪一节再读那一节；数页面、改索引、写日志这类机械工作全部由脚本做。1407 页规模下，每轮编译的 token 消耗保持稳定。

### 5. 兼容现有的检索方案，不需要推倒重来

wiki 页面就是普通的 Markdown 文件。你可以把它们作为语料，放进现成的向量 + BM25 混合检索里；因为每个页面本身就是整理完整的主题，检索效果会比切碎的原文更好。页面自带 frontmatter 元数据和内部链接，按 ID 取页、读全文、看目录这些常见检索需求都有现成对应。这个框架不是替换检索层，是让检索的对象变得更好。

## 机制：四件靠自觉的事，交给代码做

上面的特点要长期成立，靠的是提示词之外的代码约束：脚本、扩展、测试。每条都来自一次真实失败：

- **手工维护索引一定会漏。** 早期版本让 agent 用编辑工具手工改 index.md，有一次编辑静默吞掉了相邻的条目，事后连"漏了哪条"都查不出来。现在 index 和 log 两个文件只能由脚本写入：编译器返回一份 JSON 格式的变更清单，收尾脚本逐条重放，agent 永远不直接编辑这两个文件。
- **上下文一长，模板规则会被忘。** 只写在提示词里的格式规则，几十轮编译之后已经不在模型的注意力范围内。现在这些规则同时写进 lint 脚本，每次收尾全量检查；检查结果和上次已复核的基线对比，只报新出现的问题，存量不重复打扰。
- **删除是不可逆的。** raw/ 是事实来源，一次误删或一次 `git reset --hard` 就能造成永久损失。`safety-guard.ts` 扩展在每次工具调用前检查命令：拦截对 raw/ 的写和删（批量入库专用的 raw/books/ 除外）、`git push --force`、`git reset --hard`。主会话和所有子代理都在拦截范围内；拦截逻辑本身有单元测试，每次收尾先跑测试——检查机制自己也被检查。
- **"编译完成"不等于"没编译坏"。** 一轮批量入库 40 篇之后，没有题集就无法回答"哪个原有问题的答案变差了"。回归题集每次收尾自动跑，命中率下降就不该 commit。

还有一条分工上的原则：**人只做两类决定——库里应该有什么、有分歧的结论怎么裁。** 一个新概念值不值得单独建页、两份资料互相矛盾时信谁、要不要提交，由人拍板；编译、链接、检查、统计都交给 agent 和脚本。

## 一次编译怎么走

```
把文章放进 raw/ → 对 agent 说"编译这个"（或用 /ingest）
```

1. **路由**：主 agent（coordinator）只看原文开头几十行判断这是什么内容，从现有 wiki 里找出可能相关的页面清单，连同重点指示一起交给 compiler 子代理。主 agent 不读原文全文，全文只在编译阶段被读一次。
2. **编译**：compiler 读完整份原文，写源摘要页，更新相关的概念页和实体页，发现矛盾就写出来。
3. **记录变更**：compiler 返回变更清单，并写一份 changelog JSON；它不自己动手改 index 和 log。
4. **收尾**：主 agent 跑一条命令 `python3 scripts/finish-cycle.py`。它把十二步检查按固定顺序跑完：护栏单元测试 → append 合规校验 → 变更写入 index/log → 页面计数 → 检索注册表 → 域视图（按主题域生成的子目录）→ 源页收缩检查 → lint 全量检查 → 来源标注检查 → 待消化清单（哪些页面还没被用足）→ 回归题集 → 更新检索索引。任何一步异常都会报出来；报告里有新发现的错误时，才派 qa 子代理复核。
5. **提交**：人确认后 git commit。

提问（`/query`）同样会沉淀回库里：先用 `wiki_query` 工具找到相关页面，合成带出处链接的答案；答案值得保留，就存成综合分析页。

## 拦不住什么

- **内容质量的上限还是模型。** lint 查得出死链、孤立页、没做压缩的页面（页面行数不小于原文是明显信号）、缺来源标注，但查不出"这段总结写得平庸"。所以保留了两道人工环节：qa 独立复核，以及"新建页面要人确认"的规则。
- **护栏防失误，不防刻意绕过。** 用 bash 变量间接引用、或让 Python 程序内部写盘，绕过工具调用入口的操作拦不住。要彻底隔离得靠文件系统权限；本框架只拦日常误操作。
- **回归题集只验证"找得到"，不验证"答得对"。** 每题检查预期页面能否被检索命中，顺带检查命中页的来源标注是否完好；答案内容的正确性靠人工抽查（限制写明了，见 [eval/README.md](eval/README.md)）。
- **编译比切片贵。** 一份资料要通读全文并更新 5 到 15 个页面，入库成本明显高于直接切块向量化；回归题集也需要人出题。这笔"用一次性成本换长期质量"的账，要你自己认。

## 快速开始

前提：**pi ≥1.5.2，node ≥22.19**（pi 0.75+ 的硬要求，node 22.0–22.18 会让 `pi update` 拒绝升级 pi 自身），pi 用 npm 装：

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@latest
pi --version   # 必须 ≥1.5.2；已装过但太旧用 `pi update --self` 升级
```

用 nvm 的话注意：全局包是**每个 node 版本各一份**，升级 node 后需在新版本下重装 pi：

```bash
nvm install 22 && nvm alias default 22   # 拿最新 22.x（≥22.19）
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@latest
```

> 为什么卡这条线：项目依赖 `pi-subagents@0.91.0`（作者 nicobailon，`.pi/settings.json` 已钉版本，首次信任项目后由 pi 自动安装），其 peerDependencies 要求 **Pi ≥1.2.0**。在旧 pi 上首次运行会崩，报错长得完全看不出是版本问题：`Failed to load extension ... (0, _piCodingAgent.createCodemodeExtension) is not a function`——遇到这句就是 pi 太旧，按上面两步升级 node 和 pi 即可。
>
> 另注意：**不要手动 `npm install -g` 子代理扩展**。本仓库的子代理扩展只由 `.pi/settings.json` 声明、pi 自动装到 `.pi/npm/`（已 gitignore）。如果见过这句报错：`Failed to load extension "…/lib/node_modules/pi-subagents/bundle/index.js"`，是全局误装了一份，用 `npm uninstall -g pi-subagents` 卸掉即可。曾 fork 自旧版模板（2026-12-24 前，当时用 `@gotgenes/pi-subagents`）的用户：拉取更新后角色文件需补 `name` 字段（见 CHANGELOG），`.pi/npm/node_modules/@gotgenes/` 残留目录不删也不会被加载。

```bash
# 1. fork 本仓库并 clone
git clone <你的 fork> my-wiki && cd my-wiki && pi
#    pi 首次在本项目运行时，会询问是否信任本地资源（非交互场景用 pi -a）
#    受信任后 pi 按 .pi/settings.json 自动把 pi-subagents 装进 .pi/npm/（已 gitignore）

# 2. 把第一篇文章放进 raw/，对 agent 说"编译这个"，或直接用 /ingest
```

⚠️ 一个实际会踩的坑：如果 shell 环境变量里已经设置了 `ANTHROPIC_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`，它们的优先级高于 models.json 里的配置，会导致 401 invalid x-api-key。建议在 shell 配置里加一个 alias 清掉这三个变量。交互式启动的 pi 不会自动处理，需要自己加；headless 派发用的 `run-role.sh` 已内置清理：

```bash
alias pi='env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL pi'
```

### 提示模板

| 命令 | 用途 |
|---|---|
| `/ingest` | 编译 raw/ 里的新资料，产出和更新 wiki 页面 |
| `/query` | 检索相关页面、给出带出处的答案、建议把答案存回库里 |
| `/batch` | 批量导入外部文件夹：converter 转格式 → batch-compiler 分批 → 每批交给 compiler |
| `/convert` | 把 EPUB/PDF/DOCX 转成干净的 Markdown 入库 |

## 目录结构

```
pi-llmwiki-harness/
├── AGENTS.md              # 编译规则：三层架构、流程、质量要求（pi 自动加载进系统提示）
├── log.md                 # 活动记录，按时间追加（只能由脚本写入）
├── raw/                   # 原始资料，不允许修改（safety-guard 拦截写删）
├── wiki/                  # 编译产物（模板里是空骨架）
│   ├── sources/ concepts/ entities/ synthesis/ notes/
│   ├── index.md           # 目录页，由脚本维护（不要全文读，用 wiki_query 检索）
│   ├── index-scopes/      # 按主题域生成的子目录视图（脚本维护）
│   ├── health/            # lint 报告与已复核问题基线（不计入页数）
│   └── .changelog/        # 编译器写出的变更清单，收尾脚本消费后归档
├── templates/页面格式.md   # 页面格式规则，写页面前必读
├── eval/                  # 回归题集（每次收尾自动跑，出题规则见 eval/README.md）
├── scripts/               # 确定性脚本：收尾链、lint、计数、域视图
└── .pi/
    ├── extensions/        # 三个扩展：状态注入、wiki 工具、安全护栏
    ├── agents/            # 五个角色：compiler / qa / converter / batch-compiler / consolidator
    ├── prompts/           # /ingest /query /batch /convert
    ├── skills/            # wiki-scripting：脚本用法速查（按需加载）
    └── settings.json      # 项目依赖声明（子代理派发扩展）
```

## 文档导航

| 想知道什么 | 看哪里 |
|---|---|
| 完整流程和质量标准 | [AGENTS.md](AGENTS.md) |
| 每个脚本的参数和 changelog JSON 格式 | `.pi/skills/wiki-scripting/SKILL.md` |
| 页面怎么写、合格线是什么 | [templates/页面格式.md](templates/页面格式.md) |
| 各角色的职责和派发方式 | `.pi/agents/*.md` + `scripts/run-role.sh` |
| 回归题集怎么出题 | [eval/README.md](eval/README.md) |
| 护栏拦哪些操作、怎么测 | `.pi/extensions/safety-guard.ts` + `scripts/test-safety-guard.mts` |
| 怎么导出脱敏的公开版 | `bash scripts/export-public.sh` |
| 怎么提 PR、改动要过哪些闸门 | [CONTRIBUTING.md](CONTRIBUTING.md) |
| 信任模型和已知安全边界 | [SECURITY.md](SECURITY.md) |
| 历次行为断点（升级前看这里） | [CHANGELOG.md](CHANGELOG.md) |

## 下一步

1. **编译第一篇资料**：拿一篇文章跑通 `/ingest` → 收尾 → commit 的完整流程
2. **建自己的回归题集**：编译 10 份资料以上之后，往 `eval/golden.jsonl` 写几道"只有你的库答得出"的问题
3. **可选增强**：接一个语义检索扩展（跨项目记忆场景有用）、加一个限制每轮 token 用量的扩展

## 项目状态

0.x 阶段，main 即发布面；行为断点记在 [CHANGELOG.md](CHANGELOG.md)。贡献方式见 [CONTRIBUTING.md](CONTRIBUTING.md)，用法讨论发 [Discussions](https://github.com/0xZeus1111/pi-llmwiki-harness/discussions)，安全漏洞按 [SECURITY.md](SECURITY.md) 私密报告。

## License

MIT
