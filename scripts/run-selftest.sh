#!/usr/bin/env bash
# run-selftest.sh —— safety-guard 拦截判定纯函数的回归单测，唯一运行入口。
#
# 背景（2026-12-21 review 发现 A）：测试本体（scripts/test-safety-guard.mts）与
# 被导入布局一直兼容，但运行方式是「注释里三行手工步骤 + 写死版本号 1.7.0 +
# 无任何消费者」——等价于没有：拦截链契约实际处于无人钉状态。
# 本脚本把文档化流程固化为一条命令，并作为 finish-cycle 的非阻断步骤自动跑。
#
# 原则：环境缺失 ≠ 通过。node / pi 安装布局变化都以 E_SELFTEST_* 非零退出，
# 由 finish-cycle fail-visible 呈报（口径同 harness fail-closed/fail-visible 纪律）。
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

command -v node >/dev/null 2>&1 || {
  echo "E_SELFTEST_NODE_MISSING: 未找到 node，safety-guard 单测未执行（结果未知，非通过）" >&2
  exit 2
}
REL=$(ls -1 "$HOME/.pi/agent/install/releases/" 2>/dev/null | sort -V | tail -1)
NM="$HOME/.pi/agent/install/releases/$REL/node_modules"
[ -n "$REL" ] && [ -d "$NM" ] || {
  echo "E_SELFTEST_MODULES_MISSING: ~/.pi/agent/install/releases/*/node_modules 不存在（pi 安装布局变化，本脚本需更新）" >&2
  exit 2
}

# 隔离目录：safety-guard.ts 的包值导入需要 node_modules 可解析，测试用相对导入
D=$(mktemp -d)
trap 'rm -rf "$D"' EXIT
ln -s "$NM" "$D/node_modules"
cp "$ROOT/.pi/extensions/safety-guard.ts" "$D/safety-guard.ts"
cp "$ROOT/scripts/test-safety-guard.mts" "$D/test-safety-guard.mts"
node --experimental-strip-types "$D/test-safety-guard.mts"
