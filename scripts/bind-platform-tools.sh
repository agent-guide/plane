#!/usr/bin/env bash
# 存量员工批量绑定全部工具（幂等可重放）—— 过渡期方案。
# 绑定清单：platform-tools（ask/supplements/upload）+ url_reader + parse_document。
# 同事侧物化注入（feature/platform-tools-injection）合并后，platform-tools 部分自动 no-op。
#
#   bash scripts/bind-platform-tools.sh
#
# 逻辑：遍历租户员工 → 未绑则改稿（toolDefinitionIds += request_human_input）
#       → 发布 release → 升级部署。已绑/无部署的跳过。
set -euo pipefail
AGWMNGR="${AGWMNGR:-http://127.0.0.1:3300}"
GW_ID="${GW_ID:-agw-local}"
TENANT="${TENANT:-orch-v2}"
# 账密：优先环境变量 MGR_USER/MGR_PASS（统一入口 deploy-bundles.sh 注入），
# 否则交互输入——不硬编码默认账密（本地栈由 provision.sh 显式传 MGR_USER/MGR_PASS）
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  ADMIN_USER="$MGR_USER"
  ADMIN_PASS="$MGR_PASS"
else
  read -r -p "agwmngr 平台管理员用户名: " ADMIN_USER
  read -r -s -p "密码: " ADMIN_PASS && echo
fi
api() { curl -sf -H "Authorization: Bearer $TOKEN" "$@"; }
jsonget() { python3 -c "import json,sys; d=json.load(sys.stdin); print($1)" 2>/dev/null; }
status() { echo "  [$1] $2"; }
TOKEN=$(curl -sf -X POST "$AGWMNGR/api/admin/auth/login" \
  -H "Content-Type: application/json" \
  -d "{\"username\":\"$ADMIN_USER\",\"password\":\"$ADMIN_PASS\"}" | jsonget "d['token']") \
  || { echo "FAIL: agwmngr 登录失败"; exit 1; }
# 工具 id（五个：platform-tools 三工具 ask/supplements/upload + url_reader + parse_document）
TOOL_IDS=""
# 绑定清单（2026-12-11 定案）：只绑 Stdio MCP 工具；url_reader 是
# gateway-backed HTTP API 旧形态，由 parse_document（stdio，带 URL 取回）
# 功能覆盖——移出绑定清单、随 HTTP API 旧工具一并摘除
for TNAME in request_human_input read_attachment request_supplements upload_file parse_document; do
  TID=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/tools" \
    | jsonget "next((t['id'] for t in d.get('items',[]) if t.get('name')=='$TNAME'), '')")
  if [ -z "$TID" ]; then
    echo "  [WARN] 工具 $TNAME 不存在——先跑对应 bootstrap 脚本；跳过此工具"
  else
    TOOL_IDS="$TOOL_IDS $TID"
    status "OK" "工具 $TNAME → $TID"
  fi
done
[ -n "$TOOL_IDS" ] || { echo "FAIL: 无任何工具可绑定"; exit 1; }
export AGWMNGR TENANT TOKEN TOOL_IDS
# 旧「platform-tools」**整包引用**必须从 draft 摘除（2026-12-11 同事实证）：
# draft 里的旧绑定形态是 tool:package:{offering}:{digest}（整包引用，非定义
# 引用）——重发版时自动重解析到最新 offering，导致旧三件套与新单项工具
# 长期并存，Gateway 跨 Connector 工具重名注册终止 → turn 502（1ms/0 调用）。
# 按名摘除永远扑空（包引用无定义名）；按定义 id 反查也扑空（包引用不是
# 定义 id）。唯一可靠判据：tool:package: 前缀 + platform-tools 的 offering 号。
# PLATFORM_PACKAGE_OFFERINGS 须随该租户 platform-tools 的历史 offering 更新
# （hong-dou-shan：15/17/56；新租户接入时先查 platform_tenant_tool_packages）。
PLATFORM_PACKAGE_OFFERINGS="${PLATFORM_PACKAGE_OFFERINGS:-15,17,56}"
export PLATFORM_PACKAGE_OFFERINGS
# 遍历员工（fetch 失败必须显式报错——set -e 下静默退出曾致排障多跑四轮）
AGENTS_JSON=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents") \
  || { echo "FAIL: 员工列表读取失败（curl 退出码 $?）"; exit 1; }
[ -n "$AGENTS_JSON" ] || { echo "FAIL: 员工列表响应为空"; exit 1; }
AGENTS=$(echo "$AGENTS_JSON" | jsonget "','.join(a['id'] for a in d.get('items',[]))") \
  || { echo "FAIL: 员工列表解析失败，响应开头：$(echo "$AGENTS_JSON" | head -c 200)"; exit 1; }
echo "── 员工清单：$AGENTS"
BOUND=0; SKIPPED=0; FAILED=0
for a in ${AGENTS//,/ }; do
  DETAIL=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a") \
    || { echo "FAIL: $a 详情读取失败（curl 退出码 $?）"; FAILED=$((FAILED+1)); continue; }
  VER=$(echo "$DETAIL" | jsonget "d['version']")
  # 改稿（追加缺失的平台工具 + 摘除平台整包引用，幂等）。
  # PUT body 经临时文件传给 curl——draft 含引号/换行，shell 字符串拼接会
  # 打碎 JSON（12-11 实证：全程 400 被误报为「改稿失败」）
  BODY_FILE=$(mktemp); export BODY_FILE
  ERR_FILE=$(mktemp); export ERR_FILE
  echo "$DETAIL" | python3 -c "
import json,sys,os
d = json.load(sys.stdin)
draft = d['draft']
want = [t for t in os.environ['TOOL_IDS'].split(',') if t]
legacy_prefixes = tuple(f'tool:package:{n}:' for n in os.environ['PLATFORM_PACKAGE_OFFERINGS'].split(','))
tools = draft['resources']['toolDefinitionIds']
kept, removed = [], []
for tid in tools:
    if tid.startswith(legacy_prefixes):
        removed.append(tid); continue
    kept.append(tid)
for tid in want:
    if tid not in kept: kept.append(tid)
if removed:
    print('REMOVED:' + ','.join(removed), file=sys.stderr)
draft['resources']['toolDefinitionIds'] = kept
with open(os.environ['BODY_FILE'], 'w') as f:
    json.dump({'expected_version': d['version'], 'draft': draft}, f, ensure_ascii=False)
" 2>"$ERR_FILE"
  cat "$ERR_FILE" >&2
  HTTP=$(curl -s -o "$ERR_FILE" -w '%{http_code}' -X PUT "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a" \
    -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
    --data-binary @"$BODY_FILE")
  rm -f "$BODY_FILE"
  if [ "$HTTP" != "200" ] && [ "$HTTP" != "201" ]; then
    status "FAIL" "$a（改稿 HTTP $HTTP: $(head -c 200 "$ERR_FILE")）"
    echo "  ↳ 请求体已保留：/tmp/bind-fail-body.json（$(wc -c < "$BODY_FILE") 字节），对比排查用"
    cp "$BODY_FILE" /tmp/bind-fail-body.json
    rm -f "$ERR_FILE"; FAILED=$((FAILED+1)); continue; fi
  rm -f "$ERR_FILE"
  # 发布
  VER2=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a" | jsonget "d['version']")
  REL=$(api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a/releases" \
    -H "Content-Type: application/json" \
    -d "{\"expected_version\": $VER2}" | jsonget "d.get('number','')")
  [ -n "$REL" ] || { FAILED=$((FAILED+1)); status "FAIL" "$a（发布）"; continue; }
  # 部署新实例（upgrade 已退役，12-10：create → key-binding → apply(offline) → online）
  NEWDEP=$(api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments" \
    -H "Content-Type: application/json" \
    -d "{\"definition_id\": \"$a\", \"release_number\": $REL, \"gateway_id\": \"default\", \"request_key\": \"bind-$a-$RANDOM\"}" \
    | jsonget "d['id']")
  if [ -z "$NEWDEP" ]; then
    FAILED=$((FAILED+1)); status "FAIL" "$a（新建部署实例）"; continue; fi
  api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments/$NEWDEP/key-binding" \
    -H "Content-Type: application/json" -d "{}" >/dev/null \
    || { FAILED=$((FAILED+1)); status "FAIL" "$a（绑密钥）"; continue; }
  api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments/$NEWDEP/apply" \
    -H "Content-Type: application/json" \
    -d "{\"start_offline\": true, \"request_key\": \"bind-apply-$RANDOM\"}" >/dev/null \
    || { FAILED=$((FAILED+1)); status "FAIL" "$a（离线部署）"; continue; }
  api -X POST "$AGWMNGR/api/platform/v1/tenants/$TENANT/deployments/$NEWDEP/online" \
    -H "Content-Type: application/json" \
    -d "{\"request_key\": \"bind-online-$RANDOM\"}" >/dev/null \
    && status "OK" "$a → release $REL → 新实例 $NEWDEP 已部署上线" \
    || { FAILED=$((FAILED+1)); status "FAIL" "$a（上线）"; }
  BOUND=$((BOUND+1))
done
echo "── 完成：绑定 $BOUND / 跳过 $SKIPPED / 失败 $FAILED"
[ "$FAILED" -eq 0 ] || exit 1
