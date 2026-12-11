#!/bin/bash
# platform-tools Stdio MCP 工具包 → 阿里云 agwmngr 一键部署 + 验证
# 前置：bundle 已构建（本地 bash services/platform-tools-mcp/build-bundle.sh，
#       需带 PLANE_INTERNAL_BASE + ORCHESTRATION_INTERNAL_TOKEN 环境）
# 用法：在阿里云服务器上 bash deploy-bundle-aliyun.sh [bundle路径]
#
# 一个包（platform-tools）含三工具：request_human_input / request_supplements /
# upload_file —— 按 manifest.tools 逐个建租户工具（tool_name 选包内工具）。
# 管理端凭据从 /opt/plane/env/ 读取或交互输入（不硬编码）。
set -euo pipefail

echo "==== [1/6] 凭据与环境 ===="
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
TENANT="${TENANT:-orch-v2}"
BUNDLE="${1:-/tmp/platform-tools-bundle.zip}"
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
PKG=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools/packages?name=platform-tools&description=Platform%20tools%20(ask%20human%20%2F%20supplements%20%2F%20upload)" \
  -H "Authorization: Bearer $AT" -H "Content-Type: application/zip" \
  --data-binary @"$BUNDLE") || { echo "✘ 上传失败（bundle 格式/大小检查）"; exit 1; }
OID=$(echo "$PKG" | jq "d['offeringId']")
echo "  ✅ 工具包已上传（offering: $OID）"

echo "==== [4/6] 建租户工具（三工具逐个建，tool_name 选包内工具）===="
# name=工具名；offering_id=包 offering；tool_name=manifest.tools[].name
for TNAME in request_human_input read_attachment request_supplements upload_file; do
  case "$TNAME" in
    request_human_input) TDESC="平台工具：请求人工输入（登记即返回）" ;;
    read_attachment)     TDESC="平台工具：读取附件与节点产物内容（file_id 引用）" ;;
    request_supplements) TDESC="平台工具：票据查询执行中补充资料" ;;
    upload_file)         TDESC="平台工具：上传产出文件供用户下载" ;;
  esac
  TD=$(curl -sf -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
    -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
    -d "{\"name\":\"$TNAME\",\"description\":\"$TDESC\",\"offering_id\":\"$OID\",\"tool_name\":\"$TNAME\"}") \
    && echo "  ✅ 工具定义已建（$TNAME → $(echo "$TD" | jq "d['id']")" \
    || echo "  ⚠ $TNAME 创建失败（可能已存在，检查后重跑）"
done

echo "==== [5/6] MCP 运行环境（node）===="
NODE_BIN=$(command -v node || echo "/usr/local/bin/node")
RUNTIME=$(curl -s -H "Authorization: Bearer $AT" "$AGWMNGR/api/platform/v1/local-mcp-runtimes")
RV=$(echo "$RUNTIME" | jq "d.get('version',0)")
curl -sf -X PUT "$AGWMNGR/api/platform/v1/local-mcp-runtimes" \
  -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' \
  -d "{\"version\":$RV,\"node\":\"$NODE_BIN\",\"python\":\"\",\"uv\":\"\"}" >/dev/null && echo "  ✅ node 路径已配（$NODE_BIN）" || echo "  ⚠ 运行环境配置失败（可能已配好）"

echo "==== [6/6] 下一步 ===="
echo "✅ platform-tools 工具包部署完成（三工具）"
echo "接下来：绑定到员工（管理端改稿勾选，或 bash scripts/bind-platform-tools.sh）"
