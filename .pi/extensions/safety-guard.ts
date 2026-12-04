// .pi/extensions/safety-guard.ts — 副作用边界护栏（schema 硬规则的代码强制）
//
// 背景：pi 无内置权限弹窗（源码解读页实证），副作用边界靠 tool_call 事件钩子实现。
// 这里强制 AGENTS.md 的两条硬规则：
//   1. raw/ 不可变——write/edit 落点在 raw/（除 raw/books/ 入库）一律拦截；
//      bash 的 rm/mv/cp/重定向 触及 raw/ 同理（rm 对 raw/** 全拦，包括 books）
//   2. Git 历史不可重写——git push --force / git reset --hard 拦截
// 拦截 = 返回 { block: true, reason }，不 terminate：agent 读到 reason 可自行改道
// （如把产物写进 wiki/ 而不是 raw/）。子代理会话同样加载本扩展，compiler/qa 一并受保护。
//
// 2026-12-04 修复误拦（compiler 实测报告）：
//   - fd 复制 `2>&1`/`>&2` 不写盘，判定前剥离，不再被当作重定向
//   - 重定向/tee 精确化：只看**写入目标**是否非-books raw；命令里作为读参数的 raw 路径不触发
//   - 判定逻辑抽成导出纯函数 blockReasonForBash，可单测（见文件尾 test 说明）
// 已知局限（seatbelt 而非 sandbox）：bash 拼接绕过（变量间接引用、python -c 内部写盘）拦不住；
// 彻底隔离需要文件系统权限，超出扩展能力。

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { isToolCallEventType } from "@earendil-works/pi-coding-agent";

// 提取命令里所有 raw/ 路径 token
export function rawTokens(command: string): string[] {
  return [...command.matchAll(/raw\/[^\s;'"|)&]*/g)].map((m) => m[0]);
}

// 是否存在不在 raw/books/ 入库白名单内的 raw 路径
export function hasNonBooksRaw(command: string): boolean {
  return rawTokens(command).some((t) => !t.startsWith("raw/books/"));
}

export function touchesAnyRaw(command: string): boolean {
  return rawTokens(command).length > 0;
}

// 命令的写盘目标（重定向与 tee 的参数），剥离引号
function writeTargets(cmd: string): string[] {
  const targets: string[] = [];
  const re = /(?:>{1,2}\s*|\btee\b(?:\s+-\S+)*\s+)(?:"([^"]+)"|'([^']+)'|([^\s;|&]+))/g;
  for (const m of cmd.matchAll(re)) targets.push((m[1] || m[2] || m[3] || "").replace(/^['"]/, ""));
  return targets.filter(Boolean);
}

const isRawTarget = (t: string) => /(^|\/)raw\/(?!books\/)/.test(t);

// bash 命令判定：返回拦截理由，或 null 放行（导出供单测）
export function blockReasonForBash(rawCmd: string): string | null {
  // 剥离 fd 复制（2>&1、>&2、2>>log 之外的数字目标等）：不产生文件写入
  const cmd = rawCmd.replace(/\b\d*>&\d+\b/g, " ");

  if (/\brm\b/.test(cmd) && touchesAnyRaw(cmd)) {
    return "safety-guard: 禁止删除 raw/ 下任何文件（raw 是事实来源，永不删除）。wiki 侧下架用 python3 scripts/remove-source.py。";
  }
  // mv/cp 保守拦截：源或目标触及非-books raw 都拦（mv 移出=销毁源文件）
  if (/\b(mv|cp)\b/.test(cmd) && hasNonBooksRaw(cmd)) {
    return "safety-guard: 检测到 mv/cp 触及 raw/（raw/books/ 入库除外）。raw/ 中已有文件不可修改或移出；新源入库写到 raw/books/。";
  }
  // 重定向/tee：仅当**写入目标**是非-books raw 才拦；读 raw 后重定向到别处合法
  if (writeTargets(cmd).some(isRawTarget)) {
    return "safety-guard: 检测到重定向/tee 写入 raw/（raw/books/ 入库除外）。raw/ 不可变；编译产物请写 wiki/，新源入库写到 raw/books/。";
  }
  if (/git\b[^;&|]*\bpush\b[^;&|]*(--force\b|--force-with-lease\b|\s-f\b)/.test(cmd)) {
    return "safety-guard: 禁止 force push（Git 闭环规则：变更经用户确认后普通提交）。如需撤销本地提交用 git revert。";
  }
  if (/git\b[^;&|]*\breset\b[^;&|]*--hard\b/.test(cmd)) {
    return "safety-guard: 禁止 git reset --hard（会丢弃未提交的编译产物）。放弃工作区改动请逐文件 git checkout -- <path>，或先 git stash。";
  }
  return null;
}

export default function (pi: ExtensionAPI) {
  pi.on("tool_call", async (event) => {
    // 1) 文件工具：write/edit 落点保护
    if (isToolCallEventType("write", event) || isToolCallEventType("edit", event)) {
      const input = event.input as { path?: string; file_path?: string };
      const target = String(input.path ?? input.file_path ?? "");
      const norm = target.replace(/^\.\//, "");
      const inRaw =
        norm === "raw" ||
        norm.startsWith("raw/") ||
        norm.includes("/raw/") ||
        norm.endsWith("/raw");
      if (inRaw && !norm.includes("raw/books/")) {
        return {
          block: true,
          reason: `safety-guard: raw/ 不可变（AGENTS.md Layer 1）。目标 ${target} 在 raw/ 下且不在 raw/books/ 入库白名单内。如需入库新源，写到 raw/books/（converter 职责）；编译产物请写 wiki/。`,
        };
      }
    }

    // 2) bash：破坏性操作 + raw 保护 + git 历史保护
    if (isToolCallEventType("bash", event)) {
      const input = event.input as { command: string };
      const reason = blockReasonForBash(input.command);
      if (reason) return { block: true, reason };
    }
    // 其余工具调用放行
  });
}

// 单测运行方式（node ≥22，需能解析 @earendil-works/pi-coding-agent 类型包）：
//   node --experimental-strip-types scripts/test-safety-guard.mts
