# 参与贡献

感谢你来改进这个框架。这个仓库有自己的运行纪律（见 [AGENTS.md](AGENTS.md)），对贡献的要求就是对内要求的延伸，先读这一页能省掉一轮 review。

## 什么值得提

- **缺陷**：脚本判错、护栏误拦/漏拦、收尾链输出异常——只要有"命令 + 实际输出 + 期望行为"三件套就是好 issue。
- **改进**：新脚本、lint 新检查项、角色流程调整。非平凡的改动**先开 issue 对方向**，讨论过再动手，避免白写。
- **文档**：错别字、讲不清的段落、缺失的示例，直接提 PR，不用先开 issue。

用法心得、域词表怎么划、"我的场景能不能这么用"这类开放问题请发 [Discussions](https://github.com/0xZeus1111/pi-llmwiki-harness/discussions)；issue 区只留缺陷和可落地的提案（空白 issue 已禁用）。

## PR 怎么提

1. **Fork → 分支 → 改动 → PR**，一个 PR 只装一类连贯的改动；代码、文档、契约同步必须在同一个 PR 里——本仓库历史上最大的漂移来源就是"改了 A 文件的行为，忘改 B 文件对 A 的描述"（描述同步铁律，见 AGENTS.md）。
2. **改动脚本行为时过 PR 模板的契约自查清单**：`wiki-scripting` skill 是脚本参数与 changelog JSON schema 的唯一权威，改了脚本就要同步它并更新 `contracts_synced` 日期；改收尾链还要同步 `wiki_finish_cycle` 的工具描述。
3. **测试不是可选项**。CI 会跑：全部 shell 脚本语法检查、Python 脚本编译、空库冒烟（wiki-status / wiki-lint / eval）、safety-guard 拦截判定的回归测试。本地开发请装 pi（≥1.5.2），跑 `bash scripts/run-selftest.sh` 和 `python3 scripts/finish-cycle.py --lint --shrink`。
4. **不要求为改而测，但要求判定类改动有反例**。给 lint 加检查项、给护栏加拦截规则时，PR 里要有一条能触发它的样例（负例进测试或 issue 评论均可）；只验证"正常时绿"的改动不收——恒绿的检查比没有检查更糟。
5. **raw/ 与 wiki/ 内容不属于框架**。往 raw/ 塞你的资料、wiki/ 里留下你的页面，不会被合并；模板必须保持空骨架。

## 仓库的自我约束

这个框架要求 agent 做到的，仓库自己也做到：index.md 和 log.md 只能由脚本写入（这条靠 review 把关，诚实边界见 [SECURITY.md](SECURITY.md)）；行为断点进 [CHANGELOG.md](CHANGELOG.md)（append-only）；文档里声称拦截的操作必须能在判定代码里找到对应条目，对不上按 bug 处理。

## 提交风格

`feat:` / `fix:` / `docs:` / `chore:` / `refactor:` 开头，主题行 ≤ 72 字符，细节写在 body。仓库默认中文，issue 和 PR 中英文都收。

Questions → Discussions。安全漏洞请走私密报告，见 [SECURITY.md](SECURITY.md)。
