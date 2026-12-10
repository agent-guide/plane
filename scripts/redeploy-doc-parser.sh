#!/bin/bash
# doc-parser（parse_document 工具）一键更新：重建 bundle → 上传新版本 → 更新工具定义 → 重发版物化
#
#   bash scripts/redeploy-doc-parser.sh
#
# 与 deploy-bundles.sh 的区别：只处理 doc-parser 一个工具，且走「更新」语义——
# 上传同名 bundle 会生成新 offering 版本，脚本把既有 parse_document 工具定义的
# offering_id 指到新版本（PUT），再对引用该工具的存量员工重发版 + 升级部署，
# 让网关物化新 bundle。幂等可重放（bundle sha256 未变时上传返回既有版本，不产生新版本）。
#
# 可覆盖的 env：
#   AGWMNGR / TENANT            agwmngr 地址 / 租户（默认 http://8.130.36.59:19000 / orch-v2；服务器上可用 127.0.0.1:19000）
#   MGR_USER / MGR_PASS         agwmngr 平台管理员（缺省交互输入）
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$DIR/.." && pwd)"

AGWMNGR="${AGWMNGR:-http://8.130.36.59:19000}"
TENANT="${TENANT:-orch-v2}"
TOOL_NAME="parse_document"
PKG_NAME="doc-parser"
PKG_DESC="Document parsing MCP tool (parse_document)"
TOOL_DESC="把文档（pdf/docx/xlsx/pptx/txt 等）解析成纯文本"

# ── ① 前置：doc-mcp 预打包依赖需 uv + PyPI 网络 ──────────────────────────
command -v uv >/dev/null || { echo "✘ 缺 uv——doc-mcp build-bundle.sh 预打包依赖需 uv + PyPI 网络"; exit 1; }
command -v zip >/dev/null || { echo "✘ 缺 zip"; exit 1; }

# ── ② 重建 bundle ──────────────────────────────────────────────────────
echo "════════ ② 重建 doc-parser bundle ════════"
bash "$REPO/services/doc-mcp/build-bundle.sh"

# ── ③ 登录 ─────────────────────────────────────────────────────────────
echo ""
echo "════════ ③ 登录 agwmngr ════════"
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  echo "  使用注入凭据（${MGR_USER}）"
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
jsonget() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null || true; }
api() { curl -sf -H "Authorization: Bearer $TOKEN" "$@"; }
TOKEN=$(curl -sf -X POST "$AGWMNGR/api/admin/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"$MGR_USER\",\"password\":\"$MGR_PASS\"}" | jsonget "d['token']") \
  || { echo "✘ 登录失败"; exit 1; }
echo "  ✅ 登录成功"

# ── ④ 上传 bundle → 新 offering 版本 ────────────────────────────────────
echo ""
echo "════════ ④ 上传 doc-parser 新版本 ════════"
ENC_DESC=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1]))" "$PKG_DESC")
PKG=$(curl -sS -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools/packages?name=$PKG_NAME&description=$ENC_DESC" \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/zip" \
  --data-binary @"$REPO/services/doc-mcp/dist/doc-parser-bundle.zip" 2>&1) || true
OID=$(echo "$PKG" | jsonget "d.get('offeringId','')")
VER=$(echo "$PKG" | jsonget "d.get('version','?')")
if [ -z "$OID" ]; then
  echo "✘ 上传失败，服务端响应：$PKG"
  exit 1
fi
echo "  ✅ 已上传（offering=$OID, version=${VER}）"

# ── ⑤ 更新 parse_document 工具定义指向新 offering ───────────────────────
echo ""
echo "════════ ⑤ 更新 parse_document 工具定义 ════════"
EXISTING_ID=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
  | jsonget "next((t['id'] for t in d.get('items',[]) if t.get('name')=='$TOOL_NAME'), '')")
BODY="{\"name\":\"$TOOL_NAME\",\"description\":\"$TOOL_DESC\",\"offering_id\":\"$OID\",\"tool_name\":\"$TOOL_NAME\"}"
if [ -n "$EXISTING_ID" ]; then
  api -X PUT "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools/$EXISTING_ID" \
    -H "Content-Type: application/json" -d "$BODY" >/dev/null \
    && echo "  ✅ 已更新既有工具 ${TOOL_NAME}（${EXISTING_ID}）→ offering $OID" \
    || { echo "✘ 更新工具定义失败"; exit 1; }
  TOOL_ID="$EXISTING_ID"
else
  TOOL_ID=$(api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
    -H "Content-Type: application/json" -d "$BODY" | jsonget "d['id']") \
    && echo "  ✅ 已创建工具 $TOOL_NAME → $TOOL_ID" \
    || { echo "✘ 创建工具定义失败"; exit 1; }
fi

# ── ⑥ 重发版 + 升级部署（物化新 bundle 到网关）──────────────────────────
echo ""
echo "════════ ⑥ 重发版物化新 bundle ════════"
AGENTS=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents" | jsonget "','.join(a['id'] for a in d.get('items',[]))")
PUBLISHED=0; NONE=0; FAILED=0
for a in ${AGENTS//,/ }; do
  DETAIL=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a")
  USES_TOOL=$(echo "$DETAIL" | python3 -c "
import json,sys
d = json.load(sys.stdin)
bound = set(d.get('draft',{}).get('resources',{}).get('toolDefinitionIds',[]))
print('true' if '$TOOL_ID' in bound else 'false')")
  [ "$USES_TOOL" = "true" ] || { NONE=$((NONE+1)); continue; }
  VER2=$(echo "$DETAIL" | jsonget "d['version']")
  REL=$(api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a/releases" \
    -H "Content-Type: application/json" \
    -d "{\"expected_version\": $VER2}" | jsonget "d.get('number','')") \
    || { FAILED=$((FAILED+1)); echo "  [FAIL] ${a}（发布）"; continue; }
  DEPS=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments" \
    | jsonget "','.join(x['id'] for x in d.get('items',[]) if x.get('definitionId')=='$a' and str(x.get('lifecycleState','')).lower()=='active')")
  for dep in ${DEPS//,/ }; do
    api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments/$dep/upgrade" \
      -H "Content-Type: application/json" \
      -d "{\"release_number\": $REL, \"request_key\": \"redeploy-doc-$a-$RANDOM\"}" >/dev/null \
      && echo "  ✅ $a → release $REL → 部署 $dep 已升级" \
      || { FAILED=$((FAILED+1)); echo "  [FAIL] $a 部署 $dep 升级"; }
  done
  PUBLISHED=$((PUBLISHED+1))
done
echo "── 完成：引用该工具的员工 $PUBLISHED 个已重发版 / 未引用 $NONE 个 / 失败 $FAILED"
[ "$FAILED" -eq 0 ] || exit 1

echo ""
echo "── doc-parser 更新完成：bundle 新版本已上传、工具定义已指向新 offering、网关已物化。"
echo "  验证：让数字员工解析一个 pdf/docx，确认 parse_document 仍正常出文本。"
