---
description: 对一个 raw 源文件执行完整 Ingest 编译流程
argument-hint: "<raw 文件路径>"
---
对 `$1` 执行 AGENTS.md「操作 1: Ingest」完整流程：

1. `head -30` + `wc -l` 判意图，从 frontmatter 读 tags，用 `python3 scripts/wiki-registry.py query "<关键词>"` 预取候选关联页
2. 派发 compiler 角色（subagent 工具，`subagent_type: "compiler"`）编译——源摘要页 + 概念/实体交叉引用 + changelog JSON
3. 跑 `python3 scripts/finish-cycle.py --lint --shrink` 收尾；脚本报新增 ERROR 才派 qa
4. 报告变更清单并提醒 commit

全程遵守 Token 纪律：禁止全文 read `wiki/index.md`，compiler 禁止全文 read 已有 wiki 页。
