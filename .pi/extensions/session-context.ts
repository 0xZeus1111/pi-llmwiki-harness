// .pi/extensions/session-context.ts — 迁移自 Claude Code hooks（SessionStart 状态注入 + UserPromptSubmit 探索节制）
//
// 校准依据：pi 1.5.2 官方 docs/extensions.md（本机安装包内文档）
// - 发现路径：.pi/extensions/（项目级，项目受信任后自动加载）✔ 本文件位置正确
// - before_agent_start 注入的两条路：
//   * 返回 { systemPrompt } = 整段替换，每次变更导致 provider 缓存 miss —— 不采用
//   * 原地修改 event.systemPromptOptions.sections —— Pi 对各节 diff，只把变更节补丁给模型，保住 prompt 缓存 —— 采用
// - 探索节制是静态规则：已写入 AGENTS.md（pi 自动加载进系统提示），不在此每轮注入

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFileSync } from "node:child_process";

function wikiStatus(): string {
  try {
    return execFileSync("python3", ["scripts/wiki-status.py"], {
      cwd: process.cwd(),
      encoding: "utf8",
      maxBuffer: 16 * 1024 * 1024,
    });
  } catch (err) {
    const e = err as { message?: string; stdout?: string };
    return `wiki-status 脚本失败: ${e.message ?? ""}`;
  }
}

export default function (pi: ExtensionAPI) {
  pi.on("before_agent_start", async (event) => {
    const sections = event.systemPromptOptions?.sections;
    if (sections && typeof sections === "object") {
      // 动态数据注入；静态规则放 AGENTS.md，不重复
      sections["wiki-status"] = wikiStatus().trim();
    }
  });
}
