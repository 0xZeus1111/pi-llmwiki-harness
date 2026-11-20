// .pi/extensions/wiki-ops.ts — wiki 确定性脚本注册为 slash 命令
//
// 校准：pi 1.5.2 官方 docs/extensions.md
// - 签名：pi.registerCommand(name, { description, handler: async (args, ctx) => {...} })
// - 同名命令多扩展共存时 pi 自动加 /name:1 /name:2 后缀
// - 输出经 pi.sendMessage({ customType, content, display: true })：TUI 渲染 + 进入 LLM 上下文

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFileSync } from "node:child_process";

function run(script: string, args: string[] = []): string {
  try {
    return execFileSync("python3", [script, ...args], {
      cwd: process.cwd(),
      encoding: "utf8",
      maxBuffer: 16 * 1024 * 1024,
    }).trim();
  } catch (err) {
    const e = err as { message?: string; stdout?: string; status?: number };
    return `脚本失败: ${script} (exit ${e.status ?? "?"})\n${e.stdout ?? ""}\n${e.message ?? ""}`;
  }
}

function argList(raw: string): string[] {
  return raw.trim().split(/\s+/).filter(Boolean);
}

export default function (pi: ExtensionAPI) {
  const emit = (customType: string, text: string) => {
    pi.sendMessage({ customType, content: text, display: true });
  };

  pi.registerCommand("wiki-status", {
    description: "页面计数 + 未编译 raw（scripts/wiki-status.py）",
    handler: async () => emit("wiki-status", run("scripts/wiki-status.py")),
  });

  pi.registerCommand("wiki-registry", {
    description: "用法: /wiki-registry lookup <slug> | query <关键词>",
    handler: async (args) =>
      emit("wiki-registry", run("scripts/wiki-registry.py", argList(args))),
  });

  pi.registerCommand("lint", {
    description: "确定性健康检查，报告落盘 wiki/health/",
    handler: async () => emit("wiki-lint", run("scripts/wiki-lint.py")),
  });

  pi.registerCommand("finish-cycle", {
    description: "编译收尾一条命令（可带 --lint --shrink）",
    handler: async (args) =>
      emit("finish-cycle", run("scripts/finish-cycle.py", argList(args))),
  });
}
