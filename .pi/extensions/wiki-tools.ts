// .pi/extensions/wiki-tools.ts — wiki 确定性操作注册为 LLM 原生工具
//
// 依据：pi 1.5.2 docs/extensions.md「Custom Tools」
// - pi.registerTool({ name, label, description, promptSnippet, promptGuidelines, parameters, execute })
// - parameters 用 typebox Type.Object（JSON Schema 校验；LLM 看到结构化签名，不再拼 shell）
// - promptSnippet：一行进入默认系统提示 <tools> 节；promptGuidelines 追加到 <rules>
//   （每条 guideline 必须点名工具本身，不能用"this"——模型不知道"this"指谁）
// bash + python3 脚本仍是权威回退路径（脚本契约见 /skill:wiki-scripting）

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { execFileSync } from "node:child_process";

function run(script: string, args: string[] = [], timeoutMs = 120_000): string {
  try {
    return execFileSync("python3", [script, ...args], {
      cwd: process.cwd(),
      encoding: "utf8",
      maxBuffer: 16 * 1024 * 1024,
      timeout: timeoutMs,
    }).trim();
  } catch (err) {
    const e = err as { message?: string; stdout?: string; status?: number };
    return `脚本失败: ${script} (exit ${e.status ?? "?"})\n${e.stdout ?? ""}\n${e.message ?? ""}`;
  }
}

function text(output: string) {
  return { content: [{ type: "text" as const, text: output }], details: {} };
}

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "wiki_status",
    label: "Wiki Status",
    description:
      "页面计数（sources/concepts/entities/synthesis/notes）+ 未编译 raw 清单。会话启动、路由决策、收尾后调用。",
    promptSnippet: "wiki 页面计数与未编译源清单",
    promptGuidelines: [
      "用 wiki_status 做计数与路由，禁止全文读 wiki/index.md 或自己写扫描逻辑。",
    ],
    parameters: Type.Object({}),
    async execute() {
      return text(run("scripts/wiki-status.py"));
    },
  });

  pi.registerTool({
    name: "wiki_lookup",
    label: "Wiki Lookup",
    description:
      "查单个 wiki 页的元数据（frontmatter、出站 wikilinks、一句话 summary）。更新页面前必调，避免整页读入。",
    promptSnippet: "按 slug 查 wiki 页元数据",
    promptGuidelines: [
      "更新任何已有 wiki 页前先用 wiki_lookup 拿 frontmatter 与关联页，再按节 sed 读正文。",
    ],
    parameters: Type.Object({
      slug: Type.String({
        description: "页面 slug，如 entities/Pi 或 中文概念名（不含 .md）",
      }),
    }),
    async execute(_toolCallId, params) {
      return text(run("scripts/wiki-registry.py", ["lookup", params.slug]));
    },
  });

  pi.registerTool({
    name: "wiki_query",
    label: "Wiki Query",
    description:
      "按标签/关键词检索相关 wiki 页（Query 流程第一步）。返回候选页列表。",
    promptSnippet: "按关键词检索 wiki 相关页",
    promptGuidelines: [
      "回答 wiki 内容相关问题前，先用 wiki_query 定位候选页，而不是猜文件名或全文读 index。",
      "关键词召回不稳（换词问法/跨主题联想）时改用 bm_search(mode=semantic)——bm 项目已索引 wiki/ 全目录，不自建向量索引。",
    ],
    parameters: Type.Object({
      keywords: Type.String({
        description: "标签或关键词，空格分隔，如 'pi agent架构'",
      }),
    }),
    async execute(_toolCallId, params) {
      return text(run("scripts/wiki-registry.py", ["query", params.keywords]));
    },
  });

  pi.registerTool({
    name: "wiki_lint",
    label: "Wiki Lint",
    description:
      "全量健康检查：断链/孤儿/矛盾/过时/格式/知识网络/draft 门槛（draft_citation）。报告区分新增/存量（wiki/health/.baseline.json 降噪基线），落盘 wiki/health/；stats 含 orphans/draft_pages/placeholder_sections（消化队列数据源）。",
    promptSnippet: "wiki 健康检查（新增 vs 存量基线）",
    promptGuidelines: [
      "lint 用 wiki_lint 触发，人工只复核报出的新增问题（存量已入基线）；修完一批后跑 --update-baseline 重刷基线。",
      "断链预防：页面改名必须在新页 frontmatter 加 aliases: 旧名（见 templates/页面格式.md）。",
    ],
    parameters: Type.Object({
      flags: Type.Optional(
        Type.String({ description: "附加 flag：'--update-baseline'（标存量降噪）/ '--summary'（快速概要）/ '--fix'" })
      ),
    }),
    async execute(_toolCallId, params) {
      const extra = (params.flags ?? "").trim().split(/\s+/).filter(Boolean);
      return text(run("scripts/wiki-lint.py", extra));
    },
  });

  pi.registerTool({
    name: "wiki_finish_cycle",
    label: "Wiki Finish Cycle",
    description:
      "编译收尾一条命令：safety-guard 单测(非阻断,fail-visible) → append 合规 → changelog 落表(operations 重放) → 计数 → registry → scope 域视图 → sources-shrink → lint(新增/存量) → claims 机检+时间判据 → 消化队列(含 hub 覆盖建议) → 金标回归 → bm reindex；非阻断项异常只报告（执行失败/结果未知也会喊，不当通过）。compiler 写完页面 + changelog JSON 后必须调用。",
    promptSnippet: "编译收尾全包（changelog 落表 + lint）",
    promptGuidelines: [
      "任何 ingest/batch 写盘后，收尾只调 wiki_finish_cycle 一次；index.md 与 log.md 永不手工编辑。",
    ],
    parameters: Type.Object({
      flags: Type.Optional(
        Type.String({ description: "附加 flag，如 '--lint --shrink'" })
      ),
    }),
    async execute(_toolCallId, params) {
      const extra = (params.flags ?? "").trim().split(/\s+/).filter(Boolean);
      return text(run("scripts/finish-cycle.py", extra));
    },
  });
}
