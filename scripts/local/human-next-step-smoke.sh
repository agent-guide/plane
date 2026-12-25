#!/bin/bash
# 真实链验收：人工确认节点配了分支后固定由处理人选下一步。
#
# 流程：start（人工，仅配置 mode，不传 byHuman）→〔进入录入 | 补齐资料〕→ 两个后续人工步骤。
# MODE=single（默认）验证单选与剪枝；MODE=multiple 验证多选同时执行。
# 全程不调模型，只走 api + Airflow 传感器，验证：
#   ① 登录并创建独立项目；
#   ② 发布期校验：数字员工节点的分派不指定兜底的审批人、或勾选由审批人选，建版本被拒；
#   ③ 发布并启动，分派节点编译为由审批人选；
#   ④ 确认单带「下一步」选项；不选就批准被拦下，状态不变；
#   ⑤ 选「进入录入」后批准：分派节点成功、所选分支的步骤开始等确认、未选分支跳过；
#      后续步骤确认后执行完成，时间线记下所选下一步。
# 业务库只做只读查询（经 Django ORM，与 api 同一份 env）。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
MODE="${MODE:-single}"
[[ "$MODE" = single || "$MODE" = multiple ]] || fail "MODE 只支持 single / multiple"
JAR="/tmp/human-next-step-${MODE}-cookies.txt"; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"
BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"
STAMP="$(date +%s)"; IDENT="H${STAMP: -6}"; CSRF=""
call() {
  local m=$1 u=$2 body="" json=0; shift 2
  [ "${1:-}" = "--json" ] && { json=1; body="$2"; shift 2; }
  local out; out="$(mktemp)"; local code
  if [ "$json" = 1 ]; then
    code=$(curl -s -o "$out" -w '%{http_code}' -b "$JAR" -c "$JAR" -X "$m" "$u" -H "Content-Type: application/json" -H "X-CSRFToken: $CSRF" -H "Referer: http://localhost:$WEB_PORT/" --data "$body")
  else
    code=$(curl -s -o "$out" -w '%{http_code}' -b "$JAR" -c "$JAR" -X "$m" "$u" -H "X-CSRFToken: $CSRF" -H "Referer: http://localhost:$WEB_PORT/")
  fi
  if [[ "$code" != 2* ]]; then echo "HTTP $code for $m $u" >&2; head -c 500 "$out" >&2; echo >&2; rm -f "$out"; return 1; fi
  cat "$out"; rm -f "$out"
}
# post_code <url> <json>：只回状态码，响应体留在 /tmp/human-next-step-reject.json（断言被拒的请求）
post_code() {
  curl -s -o /tmp/human-next-step-reject.json -w '%{http_code}' -b "$JAR" -c "$JAR" -X POST "$1" \
    -H "Content-Type: application/json" -H "X-CSRFToken: $CSRF" -H "Referer: http://localhost:$WEB_PORT/" --data "$2"
}
# jq 取标量（原样打印）；jq_json 取列表/字典（按 JSON 打印）
jq() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }
jq_json() { python3 -c "import json,sys;d=json.load(sys.stdin);print(json.dumps($1, ensure_ascii=False))"; }
runtime() { curl -s -b "$JAR" "$RUNTIME"; }
pending_for() { runtime | jq "next((a['id'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('$1_')),'')"; }
rejected_code() { jq "d.get('code')" < /tmp/human-next-step-reject.json; }
reject_detail() { echo "HTTP ${CODE}：$(head -c 200 /tmp/human-next-step-reject.json)"; }
# orm <python 表达式>：只读查询业务库，结果以 JSON 打印
orm() {
  (cd "$API_DIR" && set -a && . ./.env && set +a && .venv/bin/python manage.py shell -c \
    "import json
from plane.orchestration.models import NodeRuntimeRecord, WorkflowVersion, ExecutionIssueLink
print('SMOKE_JSON' + json.dumps($1, ensure_ascii=False, default=str))" 2>/dev/null) | sed -n 's/^SMOKE_JSON//p'
}
expect_reject() { # expect_reject <错误码> <说明>
  [ "${CODE}" = 400 ] && [ "$(rejected_code)" = "$1" ] && ok "$2 → $1" || fail "未拦下：$2（$(reject_detail)）"
}

step "① 登录并创建独立项目"
CSRF=$(curl -s -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
curl -s -o /dev/null -b "$JAR" -c "$JAR" -X POST "$API/auth/sign-in/" -H "X-CSRFToken: $CSRF" -H "Referer: http://localhost:3000/" --data-urlencode "email=$PLANE_ADMIN_EMAIL" --data-urlencode "password=$PLANE_ADMIN_PASSWORD"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
UID_ME=$(curl -s -b "$JAR" "$API/api/users/me/" | jq "d['id']")
if [ "${FIXED_PROJECT_ID:-}" ]; then
  PID="$FIXED_PROJECT_ID"; TID="${FIXED_TEAM_ID:?固定项目必须同时提供 FIXED_TEAM_ID}"
  PBASE="$BASE/projects/$PID"
  ok "复用固定验收项目与团队，不新建项目"
else
  call POST "$BASE/projects/" --json "{\"name\":\"nextstep$STAMP\",\"identifier\":\"$IDENT\",\"network\":2}" >/tmp/human-next-step-p.json
  PID=$(jq "d['id']" < /tmp/human-next-step-p.json); PBASE="$BASE/projects/$PID"
  call POST "$BASE/agent-teams/" --json "{\"name\":\"next-step-team-$STAMP\",\"objective\":\"next step\"}" >/tmp/human-next-step-t.json
  TID=$(jq "d['id']" < /tmp/human-next-step-t.json)
  call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"human\",\"role\":\"owner\",\"userId\":\"$UID_ME\",\"sequence\":1}" >/dev/null
  call POST "$BASE/agent-teams/$TID/activate/" --json '{}' >/dev/null
  call POST "$PBASE/team-bindings/" --json "{\"teamId\":\"$TID\"}" >/dev/null
fi
call POST "$PBASE/workflows/" --json "{\"name\":\"next-step-flow-$STAMP\",\"description\":\"next step\"}" >/tmp/human-next-step-w.json
WID=$(jq "d['id']" < /tmp/human-next-step-w.json)

step "② 发布期校验：数字员工节点的分派必须有兜底的审批人，且不能由审批人选"
# 存草稿不编译；编译发生在从草稿建版本时，所以断言落在「建版本」上。
AGENT_GRAPH='{"version":1,"nodes":[
{"id":"work","type":"agent","position":{"x":80,"y":200},"data":{"name":"起草","prompt":"draft","expertId":"agent:orch-v2:chat-employee"}},
{"id":"a","type":"human_confirm","position":{"x":360,"y":100},"data":{"name":"甲","message":"a"}},
{"id":"b","type":"human_confirm","position":{"x":360,"y":300},"data":{"name":"乙","message":"b"}}],
"edges":[
{"id":"e1","source":"work","target":"a","label":"A","dispatch":__DISPATCH__},
{"id":"e2","source":"work","target":"b","label":"B","dispatch":__DISPATCH__}]}'
CFG='{"mode":"single"}'
call PATCH "$PBASE/workflows/$WID/" --json "{\"draft\":${AGENT_GRAPH//__DISPATCH__/$CFG}}" >/dev/null
CODE=$(post_code "$PBASE/workflows/$WID/versions/" '{}')
expect_reject workflow_approver_unavailable "数字员工节点的分派未指定兜底的审批人"
CFG="{\"mode\":\"single\",\"approverUserIds\":[\"$UID_ME\"],\"byHuman\":true}"
call PATCH "$PBASE/workflows/$WID/" --json "{\"draft\":${AGENT_GRAPH//__DISPATCH__/$CFG}}" >/dev/null
CODE=$(post_code "$PBASE/workflows/$WID/versions/" '{}')
expect_reject workflow_graph_invalid "数字员工节点勾选「由审批人选下一步」"

step "③ 发布并启动：start →〔进入录入 | 补齐资料〕（${MODE}）"
# 人工节点只传 mode：不传 byHuman，也不传任何系统路由字段。
DISPATCH="{\"mode\":\"$MODE\"}"
GRAPH="{\"version\":1,\"nodes\":[
{\"id\":\"start\",\"type\":\"human_confirm\",\"position\":{\"x\":80,\"y\":200},\"data\":{\"name\":\"主管确认\",\"message\":\"请确认并选择下一步\",\"approverUserIds\":[\"$UID_ME\"]}},
{\"id\":\"enter\",\"type\":\"human_confirm\",\"position\":{\"x\":360,\"y\":100},\"data\":{\"name\":\"进入录入\",\"message\":\"录入\",\"approverUserIds\":[\"$UID_ME\"],\"childIssue\":true}},
{\"id\":\"fix\",\"type\":\"human_confirm\",\"position\":{\"x\":360,\"y\":300},\"data\":{\"name\":\"补齐资料\",\"message\":\"补齐\",\"approverUserIds\":[\"$UID_ME\"],\"childIssue\":true}}],
\"edges\":[
{\"id\":\"e1\",\"source\":\"start\",\"target\":\"enter\",\"label\":\"进入录入\",\"dispatch\":$DISPATCH},
{\"id\":\"e2\",\"source\":\"start\",\"target\":\"fix\",\"label\":\"补齐资料\",\"dispatch\":$DISPATCH}]}"
call PATCH "$PBASE/workflows/$WID/" --json "{\"draft\":$GRAPH}" >/dev/null
call POST "$PBASE/workflows/$WID/versions/" --json '{}' >/tmp/human-next-step-v.json
VID=$(jq "d['id']" < /tmp/human-next-step-v.json)
call POST "$PBASE/workflows/$WID/versions/$VID/publish/" --json '{}' >/dev/null
SECONDS=0
while :; do
  VST=$(curl -s -b "$JAR" "$PBASE/workflows/$WID/" | jq "next((v['status'] for v in d['versions'] if v['id']=='$VID'),'')" 2>/dev/null || echo "")
  [ "$VST" = "published" ] && break
  [ $SECONDS -ge 240 ] && fail "发布未收口"
  sleep 3
done
ROUTE=$(orm "[(n['dispatch']['mode'], n['dispatch']['byHuman'], n.get('approverUserIds'), any(k in n['dispatch'] for k in ('prompt','expertId','internalRouter'))) for n in WorkflowVersion.objects.get(id='$VID').definition['nodes'] if n['key']=='start_0']")
[[ "$ROUTE" == *"\"$MODE\", true, [\"$UID_ME\"], false]"* ]] \
  && ok "分派配置直接归人工源节点：无内部路由、判断员工或判断规则" || fail "源节点分派编译结果不对：${ROUTE}"
HUMAN_LEGACY=$(orm "[(n['key'], 'options' in n, 'freeText' in n) for n in WorkflowVersion.objects.get(id='$VID').definition['nodes'] if n['type']=='human_approval']")
[[ "$HUMAN_LEGACY" != *true* ]] && ok "新发布人工节点不含自定义选项或补充内容必填开关" || fail "人工节点仍带入旧配置：${HUMAN_LEGACY}"
call PATCH "$PBASE/team-bindings/" --json "{\"workflowVersionId\":\"$VID\"}" >/dev/null
call POST "$PBASE/issues/" --json "{\"name\":\"next-step-$STAMP\",\"description_html\":\"<p>next step</p>\",\"priority\":\"medium\"}" >/tmp/human-next-step-i.json
ISSUE=$(jq "d['id']" < /tmp/human-next-step-i.json)
RUNTIME="$PBASE/work-items/$ISSUE/runtime/"
SECONDS=0; AID=""
while :; do
  AID=$(pending_for start)
  [ -n "$AID" ] && break
  [ $SECONDS -ge 90 ] && fail "90s 内未出现 start 的待确认单"
  sleep 2
done
ok "start 停下等待确认"
if [ "${PAUSE_BEFORE_ANSWER:-0}" = 1 ]; then
  printf '%s %s %s\n' "$PID" "$ISSUE" "$AID" > /tmp/human-fixed-target.txt
  ok "已暂停在固定项目的人工确认单，供浏览器验收"
  exit 0
fi

step "④ 确认单带下一步；不选就批准被拦下"
APPROVAL=$(curl -s -b "$JAR" "$BASE/agent-teams/approvals/" | jq_json "next(a for a in d if a['id']=='$AID')")
STEPS=$(printf '%s' "$APPROVAL" | jq_json "[o['label'] for o in (d.get('nextSteps') or {}).get('options',[])]")
[ "$STEPS" = '["进入录入", "补齐资料"]' ] && ok "确认单的下一步选项 = 分支名称" || fail "确认单未带下一步选项：${STEPS}"
CODE=$(post_code "$BASE/agent-teams/approvals/$AID/" '{"decision":"approved","reason":"go"}')
expect_reject next_step_required "未选下一步就批准"
[ -n "$(pending_for start)" ] && ok "被拦下后确认单仍在待答" || fail "被拦下后确认单消失"
EXID=$(runtime | jq "d.get('executionId') or ''")
STATE=$(orm "[r.status for r in NodeRuntimeRecord.objects.filter(execution_id='$EXID', node_key='start_0')]")
[ "$STATE" = '["waiting_human"]' ] && ok "被拦下后节点仍在等待确认" || fail "被拦下后节点状态被改动：${STATE}"

step "⑤ 选择方向并批准（${MODE}）"
if [ "$MODE" = single ]; then
  SELECTED='["进入录入"]'
  SUPPLEMENTS='[{"branch":"进入录入","reason":"录入方向专属说明","attachmentIds":[]}]'
else
  SELECTED='["进入录入", "补齐资料"]'
  SUPPLEMENTS='[{"branch":"进入录入","reason":"录入方向专属说明","attachmentIds":[]},{"branch":"补齐资料","reason":"补料方向专属说明","attachmentIds":[]}]'
fi
call POST "$BASE/agent-teams/approvals/$AID/" --json "{\"decision\":\"approved\",\"reason\":\"资料齐全\",\"selectedBranches\":$SELECTED,\"branchSupplements\":$SUPPLEMENTS}" >/dev/null
# 分支上的步骤记录由 Airflow 传感器首次探测时才建：等传感器把两条分支都探到。
SECONDS=0; ENTER=""; FIX=""
while :; do
  ROWS=$(orm "sorted((r.node_key, r.status, (r.result.get('dispatch') or {}).get('chosenBranches')) for r in NodeRuntimeRecord.objects.filter(execution_id='$EXID'))")
  ENTER=$(pending_for enter)
  FIX=$(pending_for fix)
  if [ "$MODE" = single ]; then
    if printf '%s' "${ROWS}" | grep -qF '["fix_2", "skipped",' && [ -n "$ENTER" ]; then break; fi
  elif [ -n "$ENTER" ] && [ -n "$FIX" ]; then
    break
  fi
  [ $SECONDS -ge 90 ] && break
  sleep 2
done
echo "${ROWS}" | sed 's/^/     /'
printf '%s' "${ROWS}" | grep -qF "[\"start_0\", \"success\", $SELECTED]" \
  && ok "人工源节点成功并记下处理人所选，全程不调模型" || fail "人工源未成功或未记下所选下一步"
BRANCH_OUTPUTS=$(orm "next((r.result or {}).get('branchSupplements') for r in NodeRuntimeRecord.objects.filter(execution_id='$EXID', node_key='start_0'))")
[[ "$BRANCH_OUTPUTS" == *"方向专属说明"* ]] && ok "所选方向的专属说明已写入节点产出" || fail "方向补充未写入节点产出：${BRANCH_OUTPUTS}"
if [ "$MODE" = single ]; then
  printf '%s' "${ROWS}" | grep -qF '["fix_2", "skipped",' && ok "未选的「补齐资料」跳过" || fail "未选分支未跳过"
  [ -n "$ENTER" ] && ok "所选分支的步骤开始等待确认" || fail "90s 内未出现「进入录入」的待确认单"
  [ -z "$FIX" ] && ok "未选分支没有确认单" || fail "未选分支出现了确认单"
else
  [ -n "$ENTER" ] && [ -n "$FIX" ] && ok "所选两步同时开始等待确认" || fail "多选后两步未同时出现待确认单"
  ! printf '%s' "${ROWS}" | grep -q '", "skipped",' && ok "多选没有误跳过所选分支" || fail "多选后仍有所选分支被跳过"
fi
CHILDREN=$(orm "sorted(link.issue.name for link in ExecutionIssueLink.objects.filter(execution_id='$EXID'))")
if [ "$MODE" = single ]; then EXPECTED_CHILDREN='[]'; else EXPECTED_CHILDREN='["补齐资料", "进入录入"]'; fi
[ "$CHILDREN" = "$EXPECTED_CHILDREN" ] && ok "子工作项数量符合单选互斥/多选并行规则" || fail "子工作项不符合走向规则：${CHILDREN}"
for NEXT_AID in $ENTER $FIX; do
  # 后续节点没有选路工作：说明/附件通过时选填，但驳回不能空提交。
  CODE=$(post_code "$BASE/agent-teams/approvals/$NEXT_AID/" '{"decision":"rejected"}')
  expect_reject approval_content_required "驳回未提供说明或附件"
  call POST "$BASE/agent-teams/approvals/$NEXT_AID/" --json '{"decision":"approved"}' >/dev/null
done
ok "后续节点通过不要求填写说明或附件"
SECONDS=0
while :; do
  ST=$(runtime | jq "d.get('businessStatus') or ''")
  [ "$ST" = completed ] && break
  [ "$ST" = failed ] && fail "执行失败"
  [ $SECONDS -ge 60 ] && fail "执行未收口（${ST}）"
  sleep 2
done
ok "执行完成"
CHOSEN=$(runtime | jq_json "next((e.get('chosenBranches') for seg in d.get('executions',[]) for e in seg.get('timeline',[]) if e.get('kind')=='approval' and e.get('status')=='approved'),None)")
[ "$CHOSEN" = "$SELECTED" ] && ok "时间线记下所选下一步" || fail "时间线未记下所选下一步：${CHOSEN}"
echo "mode=${MODE} issue=${ISSUE} workflow=${WID}"
