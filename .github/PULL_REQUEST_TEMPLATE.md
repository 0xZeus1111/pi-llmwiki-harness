## 这个 PR 改了什么

（一句话。类型：fix / feat / refactor / docs / chore）

## 对应 issue

Closes #（纯文档小修可不填）

## 契约同步自查（改脚本行为必填，只改文档可跳过）

- [ ] 改了 `scripts/` 下脚本的行为/步骤/输出字段 → 已同步 `.pi/skills/wiki-scripting/SKILL.md`，并更新其 `contracts_synced` 日期
- [ ] 改了收尾链 → 已同步 `.pi/extensions/wiki-tools.ts` 里 `wiki_finish_cycle` 的工具描述
- [ ] 改了角色行为 → 已同步受影响的 `.pi/agents/*.md`
- [ ] 同一概念在多处定义（如 hub 判据）→ 各处措辞逐字一致或显式标注「口径同 X」

## 副作用边界自查

- [ ] 本 PR 没有改动 raw/ 下的任何已有文件（入库新源除外）
- [ ] 本 PR 没有手工编辑 wiki/index.md 或 log.md

## 验证

- [ ] 本地 `python3 scripts/finish-cycle.py --lint --shrink` 跑通，无 🆕 新增 ERROR
- [ ] 涉及护栏/工具改动：`bash scripts/run-selftest.sh` 全绿
- [ ] 行为断点（消费者升级需要知道的）：已在 CHANGELOG.md 追加一行；没有可写「无断点」

## 备注

（截图/报告片段/有意留下的取舍，可删）
