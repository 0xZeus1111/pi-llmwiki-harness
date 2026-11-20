---
description: 提问并触发知识复利（Query-as-contribution）
argument-hint: "<问题>"
---
按 AGENTS.md「操作 2: Query」处理：**$@**

1. `python3 scripts/wiki-registry.py query "<关键词>"` 定位相关页（禁止全文 read index.md）
2. 读相关 wiki 页，合成带引用的答案
3. 如果答案有持久价值（比较分析、新发现的连接、综合视角），主动建议 filed back 到 `wiki/synthesis/` 作为永久页面
