#!/usr/bin/env bash
# 角色派发（pi 1.5.2 校准，flags 来自官方 --help）：
#   -p                      非交互：处理完退出
#   --no-session            不落会话文件（ephemeral）
#   --append-system-prompt  角色提示词追加到默认系统提示（保留 pi 工具使用指引；
#                           如需完全接管提示词改用 --system-prompt）
#   -a                      信任项目本地文件（headless 无法响应信任弹窗；本项目为用户自有）
# 隔离会话/并行子代理的完整替代：pi install -l npm:pi-subagents@0.91.0（本项目已钉版安装）
#
# 用法: scripts/run-role.sh <compiler|qa|converter|batch-compiler|consolidator> "<任务描述>"
set -euo pipefail

ROLE="${1:?用法: run-role.sh <role> <task>  (role: compiler|qa|converter|batch-compiler|consolidator)}"
TASK="${2:?缺少任务描述}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PROMPT_FILE="$ROOT/.pi/agents/${ROLE}.md"

[ -f "$PROMPT_FILE" ] || { echo "未知角色: $ROLE（agents/ 下没有 ${ROLE}.md）" >&2; exit 1; }

# 可选模型覆盖：PI_MODEL=provider/model scripts/run-role.sh <role> "<task>"
# 未设置时用 pi settings.json 的 defaultModel
if [ -n "${PI_MODEL:-}" ]; then
  EXTRA=(--model "${PI_MODEL}")
else
  EXTRA=()
fi

# 防 Claude Code 环境变量劫持认证：ANTHROPIC_API_KEY/AUTH_TOKEN/BASE_URL 的
# 优先级高于 models.json 的 apiKey（实测 401 invalid x-api-key 的根因），headless 必须清掉
exec env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL \
  pi -p --no-session -a ${EXTRA[@]+"${EXTRA[@]}"} --append-system-prompt "$(awk 'NR==1 && $0=="---" {infm=1; next} infm==1 && $0=="---" {infm=2; next} infm==2 {print}' "$PROMPT_FILE")" "$TASK"
