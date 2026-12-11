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
# 旧 HTTP API 工具定义必须从 draft 摘除（2026-12-11 定案：统一 Stdio MCP）：
# - 「platform-tools」整包（v1 遗留）——不摘则新旧两套 request_human_input
#   并存，Gateway 工具重名注册终止 → turn 502（12-11 同事实证）
# - 「url_reader」（gateway-backed HTTP API）——功能由 parse_document 覆盖
# 摘除判定按**逐 id 反查定义名**而非列表按名过滤：归档（archived）定义不在
# 列表 API 返回里，按名匹配会扑空（12-11 实证的假摘除）；按 id GET 归档
# 定义仍可命中。查不到（404）= 死引用，一并摘除。
LEGACY_NAMES="platform-tools url_reader"
export LEGACY_NAMES
# 遍历员工
AGENTS=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents" | jsonget "','.join(a['id'] for a in d.get('items',[]))")
BOUND=0; SKIPPED=0; FAILED=0
for a in ${AGENTS//,/ }; do
  DETAIL=$(api "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a")
  VER=$(echo "$DETAIL" | jsonget "d['version']")
  # 改稿（追加缺失的平台工具 + 逐 id 反查摘除旧定义，幂等）
  DRAFT=$(echo "$DETAIL" | python3 -c "
import json,sys,os,urllib.request
d = json.load(sys.stdin)
draft = d['draft']
base = os.environ['AGWMNGR'].rstrip('/') + '/api/platform/v1/tenants/' + os.environ['TENANT'] + '/tools/'
hdr = {'Authorization': 'Bearer ' + os.environ['TOKEN']}
want = [t for t in os.environ['TOOL_IDS'].split(',') if t]
legacy_names = set(os.environ['LEGACY_NAMES'].split())
kept, removed = [], []
for tid in draft['resources']['toolDefinitionIds']:
    if tid in want:
        kept.append(tid); continue
    try:
        with urllib.request.Request(base + tid, headers=hdr) as r:
            name = json.load(urllib.request.urlopen(r, timeout=30)).get('name', '')
    except Exception:
        name = ''
    if name in legacy_names or not name:
        removed.append(f'{tid}({name or \"死引用\"})'); continue
    kept.append(tid)
for tid in want:
    if tid not in kept: kept.append(tid)
if removed:
    print('REMOVED:' + ','.join(removed), file=sys.stderr)
draft['resources']['toolDefinitionIds'] = kept
print(json.dumps(draft))")
  api -X PUT "$AGWMNGR/api/platform/v1/tenants/$TENANT/agents/$a" \
    -H "Content-Type: application/json" \
    -d "{\"expected_version\": $VER, \"draft\": $DRAFT}" >/dev/null || { FAILED=$((FAILED+1)); status "FAIL" "$a（改稿）"; continue; }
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
