#!/bin/bash
# doc-mcp Stdio MCP 工具包（parse_document）→ 阿里云 agwmngr 一键部署 + 验证
# 前置：bundle 已构建（本地 bash services/doc-mcp/build-bundle.sh）
# 用法：在阿里云服务器上 bash deploy-bundle-aliyun.sh [bundle路径]
#
# python 运行时：依赖已由 build-bundle.sh 预打包进 bundle（vendor/），
# 网关按 stdio 拉起系统 python 直接跑，不再现场下载依赖——只须配 python 路径。
set -euo pipefail

echo "==== [1/6] 凭据与环境 ===="
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
TENANT="${TENANT:-orch-v2}"
BUNDLE="${1:-/tmp/doc-parser-bundle.zip}"
[ -f "$BUNDLE" ] || { echo "✘ 找不到 bundle：$BUNDLE（先在 Mac 上构建并 scp 过来）"; exit 1; }
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  echo "  使用注入凭据（$MGR_USER）"
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi

jq() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }

echo "==== [2/6] 登录 ===="
AT=$(curl -sf -X POST "$AGWMNGR/api/admin/auth/login" -H 'Content-Type: application/json' \
  -d "{\"username\":\"$MGR_USER\",\"password\":\"$MGR_PASS\"}" | jq "d['token']") || { echo "✘ 登录失败"; exit 1; }
echo "  ✅ 登录成功"

echo "==== [3/6] 上传工具包 ===="
PKG=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools/packages?name=doc-parser&description=Document%20parsing%20MCP%20tool" \
  -H "Authorization: Bearer $AT" -H "Content-Type: application/zip" \
  --data-binary @"$BUNDLE") || { echo "✘ 上传失败（bundle 格式/大小检查）"; exit 1; }
OID=$(echo "$PKG" | jq "d['offeringId']")
echo "  ✅ 工具包已上传（offering: $OID）"

echo "==== [4/6] 建租户工具 ===="
TD=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
  -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
  -d "{\"name\":\"parse_document\",\"description\":\"把文档（pdf/docx/xlsx/pptx/txt 等）解析成纯文本\",\"offering_id\":\"$OID\",\"tool_name\":\"parse_document\"}") \
  && echo "  ✅ 工具定义已建（parse_document → $(echo "$TD" | jq "d['id']")" \
  || echo "  ⚠ parse_document 创建失败（可能已存在）"

echo "==== [5/6] MCP 运行环境（uv + python）===="
UV_BIN=$(command -v uv || echo "/usr/local/bin/uv")
PY_BIN=$(command -v python3 || echo "/usr/local/bin/python3")
RUNTIME=$(curl -s -H "Authorization: Bearer $AT" "$AGWMNGR/api/platform/v1/local-mcp-runtimes")
RV=$(echo "$RUNTIME" | jq "d.get('version',0)")
curl -sf -X PUT "$AGWMNGR/api/platform/v1/local-mcp-runtimes" \
  -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
  -d "{\"version\":$RV,\"node\":\"\",\"python\":\"$PY_BIN\",\"uv\":\"$UV_BIN\"}" >/dev/null && echo "  ✅ uv=$UV_BIN python=$PY_BIN 已配" || echo "  ⚠ 运行环境配置失败（可能已配好）"

echo "==== [6/6] 下一步 ===="
echo "✅ doc-mcp 工具包部署完成（parse_document）"
echo "接下来：绑定到员工（管理端改稿勾选，或 bash scripts/bind-platform-tools.sh）"
