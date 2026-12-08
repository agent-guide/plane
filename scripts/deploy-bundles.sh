#!/bin/bash
# Stdio MCP 本地工具包 → 阿里云 agwmngr 一键部署（统一入口）
#
#   bash scripts/deploy-bundles.sh [platform包] [url包] [doc包]
#
# 前置：三个 bundle 已在 Mac 上构建并 scp 到服务器：
#   services/platform-tools-mcp/build-bundle.sh → /tmp/platform-tools-bundle.zip
#   services/url-mcp/build-bundle.sh            → /tmp/url-reader-bundle.zip
#   services/doc-mcp/build-bundle.sh            → /tmp/doc-parser-bundle.zip
#
# 流程：登录凭据读一次 → 三个工具包登记（platform-tools 三工具 / url_reader /
# parse_document）→ 存量员工绑定（改稿→发布→升级）。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PLATFORM_BUNDLE="${1:-/tmp/platform-tools-bundle.zip}"
URL_BUNDLE="${2:-/tmp/url-reader-bundle.zip}"
DOC_BUNDLE="${3:-/tmp/doc-parser-bundle.zip}"

echo "════════ 凭据（读一次，三个包共用）════════"
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  echo "  使用注入凭据（$MGR_USER）"
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
export MGR_USER MGR_PASS AGWMNGR

echo ""
echo "════════ ① platform-tools（三工具）════════"
bash "$DIR/../services/platform-tools-mcp/deploy-bundle-aliyun.sh" "$PLATFORM_BUNDLE"

echo ""
echo "════════ ② url_reader ════════"
bash "$DIR/../services/url-mcp/deploy-bundle-aliyun.sh" "$URL_BUNDLE"

echo ""
echo "════════ ③ parse_document ════════"
bash "$DIR/../services/doc-mcp/deploy-bundle-aliyun.sh" "$DOC_BUNDLE"

echo ""
echo "════════ ④ 存量员工绑定（改稿 → 发布 → 升级）════════"
bash "$DIR/bind-platform-tools.sh"

echo ""
echo "── 完成。三个 Stdio 工具包已登记 + 员工已绑定。"
echo "  验证：建卡触发，执行 trace 中应出现对应工具调用（request_human_input / url_reader / parse_document / upload_file）"
