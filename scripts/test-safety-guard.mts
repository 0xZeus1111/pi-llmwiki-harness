// scripts/test-safety-guard.mts — blockReasonForBash 回归测试（2026-12-04 误拦修复）
// 运行（需要能解析 @earendil-works/pi-coding-agent）：
//   D=$(mktemp -d) && ln -s ~/.pi/agent/install/releases/1.7.0/node_modules "$D/node_modules"
//   cp .pi/extensions/safety-guard.ts scripts/test-safety-guard.mts "$D/"
//   node --experimental-strip-types "$D/test-safety-guard.mts"
import { blockReasonForBash } from "./safety-guard.ts";

const cases: [string, boolean][] = [
  // [命令, 应拦截]
  ['python3 scripts/compiler-preflight.py "raw/Inside Pi Agent.md" --source-page wiki/sources/x.md 2>&1', false], // 事故现场：fd 复制误拦
  ["python3 scripts/wiki-lint.py 2>&1 | head -5", false],
  ["cat raw/article.md > /tmp/extract.txt", false],      // 读 raw 写到别处：合法
  ["echo x | tee raw/books/log.md", false],              // books 白名单
  ["git log --oneline > /tmp/l 2>&1", false],
  ["echo hi > raw/notes.md", true],                      // 重定向写 raw
  ["echo hi >> \"raw/notes.md\"", true],
  ["tee raw/z.md", true],
  ["rm raw/article.md", true],
  ["mv raw/a.md wiki/a.md", true],                       // mv 移出 = 销毁源
  ["cp raw/a.md wiki/a.md", true],                       // cp 保守拦截
  ["git push --force origin main", true],
  ["git reset --hard HEAD~1", true],
  ["grep -rn '2>&1' scripts/ 2>/dev/null", false],       // 无 raw 读命令
];

let fail = 0;
for (const [cmd, shouldBlock] of cases) {
  const blocked = blockReasonForBash(cmd) !== null;
  const ok = blocked === shouldBlock;
  if (!ok) fail++;
  console.log(`${ok ? "✅" : "❌"} ${shouldBlock ? "拦" : "放"}  ${cmd.slice(0, 72)}`);
}
console.log(fail === 0 ? `ALL ${cases.length} PASS` : `${fail} FAILED`);
process.exit(fail === 0 ? 0 : 1);
