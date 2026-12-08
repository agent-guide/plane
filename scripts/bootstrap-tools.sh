#!/bin/bash
# 一次性配齐全部工具（登记 + 绑定）—— 目标机本地执行，幂等可重放。
#
#   bash scripts/bootstrap-tools.sh [--check]
#
# 串起 3 个 bootstrap（平台三工具 request_human_input/request_supplements/
# upload_file + url_reader + parse_document）+ 存量员工绑定。
#
# --check：只读报告（透传给三个 bootstrap，跳过绑定——bind 会改稿/发布，
# 无只读态）。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHECK="${1:-}"

echo "═══ ① 平台三工具（request_human_input / request_supplements / upload_file）═══"
bash "$DIR/bootstrap-platform-tools.sh" "$@"

echo "═══ ② url_reader ═══"
bash "$DIR/bootstrap-url-reader.sh" "$@"

echo "═══ ③ parse_document ═══"
bash "$DIR/bootstrap-doc-parser.sh" "$@"

if [ "$CHECK" != "--check" ]; then
  echo "═══ ④ 存量员工绑定（改稿 → 发布 → 升级）═══"
  bash "$DIR/bind-platform-tools.sh"
else
  echo "═══ ④ 员工绑定：--check 模式跳过（绑定会改稿/发布，无只读态）═══"
fi

echo "── 完成。${CHECK:+（--check 只读模式）}"
echo "  未绑定的员工：管理端改稿勾选对应工具 → 发布 release → 部署升级"
