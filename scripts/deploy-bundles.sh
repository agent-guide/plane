#!/bin/bash
# Stdio MCP 本地工具包 → 阿里云 agwmngr 一键「现场构建 + 部署 + 绑定」
#
#   bash scripts/deploy-bundles.sh
#
# 在服务器上执行（git pull 后有源码）：
#   ① 前置检查 + 读 ORCHESTRATION_INTERNAL_TOKEN（podman exec plane-api 容器）
#   ② 现场构建三个 bundle（node/npx/esbuild + zip）
#   ③ 上传 + 注册三工具包 + 存量员工绑定
#
# 可覆盖的 env（无安全默认值的必须显式给）：
#   PLANE_INTERNAL_BASE          网关进程可达的 plane-api 地址（必填）：
#                                podman 生产填 http://plane-api:18101（容器名，bridge 内可达）；
#                                systemd 测试服填 http://127.0.0.1:8202（同 host 进程）
#   PLANE_API_CONTAINER          plane-api 容器名（默认 plane-api）
#   ORCHESTRATION_INTERNAL_TOKEN 内部令牌（缺省从 plane-api 容器读）
#   AGWMNGR / TENANT             agwmngr 地址 / 租户（默认 http://127.0.0.1:19000 / orch-v2）
#   MGR_USER / MGR_PASS          agwmngr 平台管理员（缺省交互输入）
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$DIR/.." && pwd)"

echo "════════ ① 前置检查 + token ════════"
for cmd in node npx zip; do
  command -v "$cmd" >/dev/null || { echo "✘ 缺 $cmd——服务端现场构建需要 node/npx/zip（npx esbuild 还需 esbuild 包或 npm 网络）"; exit 1; }
done
PLANE_API_CONTAINER="${PLANE_API_CONTAINER:-plane-api}"
if [ -z "${ORCHESTRATION_INTERNAL_TOKEN:-}" ]; then
  ORCHESTRATION_INTERNAL_TOKEN="$(podman exec "$PLANE_API_CONTAINER" printenv ORCHESTRATION_INTERNAL_TOKEN 2>/dev/null || true)"
  [ -n "$ORCHESTRATION_INTERNAL_TOKEN" ] || {
    echo "✘ 读不到 token：podman exec $PLANE_API_CONTAINER 失败，改 PLANE_API_CONTAINER，或手动 export ORCHESTRATION_INTERNAL_TOKEN"; exit 1; }
  echo "  ✅ 从 $PLANE_API_CONTAINER 读到 token"
else
  echo "  ✅ 使用 env 注入的 token"
fi
: "${PLANE_INTERNAL_BASE:?须设 PLANE_INTERNAL_BASE（网关进程可达的 plane-api 地址；podman 生产填 http://plane-api:18101，systemd 测试服填 http://127.0.0.1:8202）}"
export ORCHESTRATION_INTERNAL_TOKEN PLANE_INTERNAL_BASE

echo ""
echo "════════ ② 现场构建三个 bundle ════════"
bash "$REPO/services/platform-tools-mcp/build-bundle.sh"
bash "$REPO/services/url-mcp/build-bundle.sh"
bash "$REPO/services/doc-mcp/build-bundle.sh"

echo ""
echo "════════ ③ 登录 + 部署 + 绑定 ════════"
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  echo "  使用注入凭据（$MGR_USER）"
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
export MGR_USER MGR_PASS AGWMNGR

bash "$REPO/services/platform-tools-mcp/deploy-bundle-aliyun.sh" "$REPO/services/platform-tools-mcp/dist/platform-tools-bundle.zip"
bash "$REPO/services/url-mcp/deploy-bundle-aliyun.sh" "$REPO/services/url-mcp/dist/url-reader-bundle.zip"
bash "$REPO/services/doc-mcp/deploy-bundle-aliyun.sh" "$REPO/services/doc-mcp/dist/doc-parser-bundle.zip"
bash "$DIR/bind-platform-tools.sh"

echo ""
echo "── 完成：三个 Stdio 工具包已现场构建、登记，员工已绑定。"
echo "  验证：建卡触发，执行 trace 应出现 request_human_input / url_reader / parse_document / upload_file"
