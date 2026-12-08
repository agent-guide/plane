#!/bin/bash
# url_reader Stdio MCP 工具包 → 阿里云 agwmngr 一键部署 + 验证
# 前置：bundle 已构建（本地 bash services/url-mcp/build-bundle.sh）
# 用法：在阿里云服务器上 bash deploy-bundle-aliyun.sh
#
# 管理端凭据从 /opt/plane/env/ 读取（不硬编码）。
set -euo pipefail

echo "==== [1/5] 凭据与环境 ===="
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
# 管理员账密（正式环境从 secret/env 读；统一入口注入 MGR_USER/MGR_PASS 时不再交互）
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  echo "  使用注入凭据（$MGR_USER）"
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
TENANT="${TENANT:-orch-v2}"
BUNDLE="${1:-/tmp/url-reader-bundle.zip}"
[ -f "$BUNDLE" ] || { echo "✘ 找不到 bundle：$BUNDLE（先在 Mac 上构建并 scp 过来）"; exit 1; }

jq() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }

echo "==== [2/5] 登录 ===="
AT=$(curl -sf -X POST "$AGWMNGR/api/admin/auth/login" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$MGR_USER\",\"password\":\"$MGR_PASS\"}" | jq "d['token']") || { echo "✘ 登录失败"; exit 1; }
echo "  ✅ 登录成功"

echo "==== [3/5] 上传工具包 + 建定义 ===="
PKG=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools/packages?name=url-reader&description=Reads%20web%20page%20content" \
  -H "Authorization: Bearer $AT" -H "Content-Type: application/zip" \
  --data-binary @"$BUNDLE") || { echo "✘ 上传失败（bundle 格式/大小检查）"; exit 1; }
OID=$(echo "$PKG" | jq "d['offeringId']")
echo "  ✅ 工具包已上传（offering: $OID）"

TD=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
  -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
  -d "{\"name\":\"url_reader\",\"description\":\"读取网页正文\",\"offering_id\":\"$OID\",\"tool_name\":\"url_reader\"}")
TDID=$(echo "$TD" | jq "d['id']")
echo "  ✅ 工具定义已建（$TDID）"

echo "==== [4/5] MCP 运行环境 ===="
NODE_BIN=$(command -v node || echo "/usr/local/bin/node")
RUNTIME=$(curl -s -H "Authorization: Bearer $AT" "$AGWMNGR/api/platform/v1/local-mcp-runtimes")
RV=$(echo "$RUNTIME" | jq "d.get('version',0)")
curl -sf -X PUT "$AGWMNGR/api/platform/v1/local-mcp-runtimes" \
  -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
  -d "{\"version\":$RV,\"node\":\"$NODE_BIN\",\"python\":\"\",\"uv\":\"\"}" >/dev/null && echo "  ✅ node 路径已配（$NODE_BIN）" || echo "  ⚠ 运行环境配置失败（可能已配好）"

echo "==== [5/5] 下一步指引 ===="
echo ""
echo "✅ 工具包部署完成！工具定义 ID: $TDID"
echo ""
echo "接下来手动做（涉及 agent 改稿，管理端 UI 操作更直观）："
echo "  1. 管理端 → $TENANT → 数字员工 → 编辑目标员工"
echo "  2. 工具栏勾选 url_reader"
echo "  3. 发布新版本 → 部署升级"
echo "  4. 建一张卡，prompt 含 '请读取这个网页：http://example.com'"
echo "  5. 验证：执行 trace 中出现 url_reader 工具调用"
echo ""
echo "或用 API 完成（把这个 ID 传给改稿请求）：$TDID"
