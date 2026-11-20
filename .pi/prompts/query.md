---
description: 提问并触发知识复利（Query-as-contribution）
argument-hint: "<问题>"
---
按 AGENTS.md「Coordinator 角色 → Query」处理，遵守「Query 回答检查点」：**$@**

1. `wiki_query` 定位相关页（多试关键词：概念名/作者名/标签；禁止全文 read index.md）
2. `wiki_lookup` 拿 frontmatter，读相关 wiki 页，合成带引用的答案
3. 每个关键断言挂 `[[wikilink]]` 溯源；单源/作者自测数据在首次引用处当场标 caveat
4. 不同来源方法论目的冲突时，在合并点显式标注，不缝成流水线
5. 最后一节落回提问者场景（这套方法哪些取、哪些弃、为什么）
6. 必须：如果答案有持久价值（比较分析、新发现的连接、综合视角），主动建议 filed back 到 `wiki/synthesis/` 作为永久页面
