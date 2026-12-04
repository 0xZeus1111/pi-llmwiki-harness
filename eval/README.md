# eval/ — 金标回归题集（T2b）

编译型知识库缺的不是检索器，是**回归测试**：batch 编译后无法回答「这轮改动让哪个问题的答案变差了」。
社区（graph memory 综述 / MemoryAgentBench）用公开 benchmark 判此，本库取自查形态：

- `golden.jsonl`：金标题集。题目 = 真实查过/会查的问题；`expected_pages` = 答案应落在的页（任一命中即 hit）
- `run-eval.py`：每题走 `wiki-registry query` top-10 → hit@10；再查命中页是否有 claims 证据锚（**自足率代理判据**：有完好锚 = 不回读 raw 即可给充分证据）
- `report-<date>.md`：运行产物

## 题格式（每行一条 JSON）

```json
{"question": "钱包技术科普系列都发过哪些文章？", "expected_pages": ["AI系列公众号文章索引", "entities/Fireblocks"], "added": "2026-12-04"}
```

## 纪律

- 每批 batch/consolidate 后跑一次 `python3 eval/run-eval.py`；hit 率下降 = 编译破坏了导航，先修再 commit
- 题目持续补到 **≥20**（当前为骨架 5 题）；好题来源 = 自己上周实际问过的问题、lint 报告里的新连接
- 出题答案必须由出题人回 wiki 核实过——**题目本身也受 draft 门槛约束**：不确定答案的题不进集
- 判据局限：hit@10 只测「找得到」，不测「答得对」；答对率靠 claims 自足率代理 + 抽查
