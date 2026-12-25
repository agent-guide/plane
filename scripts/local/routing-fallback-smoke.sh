#!/bin/bash
# 真实 AI 并行验收：start → agentA ∥ agentB → final，验证同执行双 turn 并行。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
JAR=/tmp/parallel-smoke-cookies.txt; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"
BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"
STAMP="$(date +%s)"; IDENT="R${STAMP: -6}"; CSRF=""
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
jq() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }
step "① 登录并创建独立并行项目"
CSRF=$(curl -s -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
curl -s -o /dev/null -b "$JAR" -c "$JAR" -X POST "$API/auth/sign-in/" -H "X-CSRFToken: $CSRF" -H 'Referer: http://localhost:3000/' --data-urlencode "email=$PLANE_ADMIN_EMAIL" --data-urlencode "password=$PLANE_ADMIN_PASSWORD"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
UID_ME=$(curl -s -b "$JAR" "$API/api/users/me/" | jq "d['id']")
if [ "${FIXED_PROJECT_ID:-}" ]; then
  PID="$FIXED_PROJECT_ID"; TID="${FIXED_TEAM_ID:?固定项目必须同时提供 FIXED_TEAM_ID}"
  PBASE="$BASE/projects/$PID"
  if ! curl -s -b "$JAR" "$BASE/agent-teams/$TID/" | grep -q 'agent:orch-v2:chat-employee'; then
    call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"agent\",\"role\":\"worker\",\"agentDefinitionId\":\"agent:orch-v2:chat-employee\",\"sequence\":2}" >/dev/null
  fi
  ok "复用固定验收项目与团队，不新建项目"
else
  call POST "$BASE/projects/" --json "{\"name\":\"parallel$STAMP\",\"identifier\":\"$IDENT\",\"network\":2}" >/tmp/dispatch-p.json
  PID=$(jq "d['id']" < /tmp/dispatch-p.json); PBASE="$BASE/projects/$PID"
  call POST "$BASE/agent-teams/" --json "{\"name\":\"dispatch-team-$STAMP\",\"objective\":\"parallel\"}" >/tmp/dispatch-t.json
  TID=$(jq "d['id']" < /tmp/dispatch-t.json)
  call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"human\",\"role\":\"owner\",\"userId\":\"$UID_ME\",\"sequence\":1}" >/dev/null
  call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"agent\",\"role\":\"worker\",\"agentDefinitionId\":\"agent:orch-v2:chat-employee\",\"sequence\":2}" >/dev/null
  call POST "$BASE/agent-teams/$TID/activate/" --json '{}' >/dev/null
  call POST "$PBASE/team-bindings/" --json "{\"teamId\":\"$TID\"}" >/dev/null
fi
call POST "$PBASE/workflows/" --json "{\"name\":\"dispatch-flow-$STAMP\",\"description\":\"parallel\"}" >/tmp/dispatch-w.json
WID=$(jq "d['id']" < /tmp/dispatch-w.json)
GRAPH="{\"version\":1,\"nodes\":[{\"id\":\"start\",\"type\":\"agent\",\"position\":{\"x\":80,\"y\":200},\"data\":{\"name\":\"start\",\"prompt\":\"只回答四个字：冒烟通过\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"agentA\",\"type\":\"agent\",\"position\":{\"x\":360,\"y\":100},\"data\":{\"name\":\"agentA\",\"childIssue\":true,\"prompt\":\"只回答四个字：冒烟通过\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"agentB\",\"type\":\"agent\",\"position\":{\"x\":360,\"y\":300},\"data\":{\"name\":\"agentB\",\"childIssue\":true,\"prompt\":\"只回答四个字：冒烟通过\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"final\",\"type\":\"human_confirm\",\"position\":{\"x\":640,\"y\":200},\"data\":{\"name\":\"final\",\"message\":\"final\",\"approverUserIds\":[\"$UID_ME\"]}}],\"edges\":[{\"source\":\"start\",\"target\":\"agentA\",\"label\":\"普通处理\",\"description\":\"主管处理\",\"dispatch\":{\"mode\":\"multiple\",\"prompt\":\"选择所有适用分支\",\"approverUserIds\":[\"$UID_ME\"]}},{\"source\":\"start\",\"target\":\"agentB\",\"label\":\"加急处理\",\"description\":\"报关处理\",\"dispatch\":{\"mode\":\"multiple\",\"prompt\":\"选择所有适用分支\",\"approverUserIds\":[\"$UID_ME\"]}},{\"source\":\"agentA\",\"target\":\"final\"},{\"source\":\"agentB\",\"target\":\"final\"}]}"
call PATCH "$PBASE/workflows/$WID/" --json "{\"draft\":$GRAPH}" >/dev/null
call POST "$PBASE/workflows/$WID/versions/" --json '{}' >/tmp/dispatch-v.json
VID=$(jq "d['id']" < /tmp/dispatch-v.json)
call POST "$PBASE/workflows/$WID/versions/$VID/publish/" --json '{}' >/dev/null
SECONDS=0
while :; do
  VST=$(curl -s -b "$JAR" "$PBASE/workflows/$WID/" | jq "next((v['status'] for v in d['versions'] if v['id']=='$VID'),'')" 2>/dev/null || echo "")
  [ "$VST" = "published" ] && break
  [ $SECONDS -ge 240 ] && fail "发布未收口"
  sleep 3
done
call PATCH "$PBASE/team-bindings/" --json "{\"workflowVersionId\":\"$VID\"}" >/dev/null
call POST "$PBASE/issues/" --json "{\"name\":\"dispatch-$STAMP\",\"description_html\":\"<p>parallel</p>\",\"priority\":\"medium\"}" >/tmp/dispatch-i.json
ISSUE=$(jq "d['id']" < /tmp/dispatch-i.json)
RUNTIME="$PBASE/work-items/$ISSUE/runtime/"
approve_node() {
  local node=$1 aid
  SECONDS=0
  while :; do
    aid=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['id'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('${node}_')),'')")
    [ -n "$aid" ] && break
    [ $SECONDS -ge 60 ] && fail "60s 内未出现节点 $node 的待确认单"
    sleep 2
  done
  call POST "$BASE/agent-teams/approvals/$aid/" --json '{"decision":"approved"}' >/dev/null
  ok "$node 已确认"
}
step "② 数字员工完成工作后，连续非法分派转人工选路"
# 分派来源必须是数字员工/工具节点；人工节点现在直接由处理人选方向，不走系统判断。
SECONDS=0
while :; do
  AID=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['id'] for a in d.get('pendingApprovals',[]) if a.get('kind')=='branch_selection'),'')")
  [ -n "$AID" ] && break
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = failed ] && fail "分派直接失败，未形成人工选路单"
  [ $SECONDS -ge 90 ] && fail "90s 内未出现人工选路单"
  sleep 2
done
if [ "${PAUSE_BEFORE_ANSWER:-0}" = 1 ]; then
  printf '%s %s\n' "$PID" "$ISSUE" > /tmp/routing-fallback-target.txt
  ok "已在兜底选路单暂停，供浏览器验收"
  exit 0
fi
call POST "$BASE/agent-teams/approvals/$AID/" --json '{"decision":"approved","reason":"选路公共说明","selectedBranches":["普通处理","加急处理"],"branchSupplements":[{"branch":"普通处理","reason":"普通方向补充","attachmentIds":[]},{"branch":"加急处理","reason":"加急方向补充","attachmentIds":[]}]}' >/dev/null
ok "人工同时选择两条合法分支，未重做上游"
ROUTE_OUTPUT=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "from plane.orchestration.models import NodeRuntimeRecord; r=NodeRuntimeRecord.objects.get(execution__issue_id='$ISSUE',node_key='start_0'); print(r.result.get('output')); print(r.result.get('dispatch',{}).get('chosenBranches')); print([x.get('output') for x in r.result.get('branchSupplements',[])])" 2>/dev/null | tail -3 | tr '\n' ' ')
[[ "$ROUTE_OUTPUT" == *"['普通处理', '加急处理']"* && "$ROUTE_OUTPUT" == *"普通方向补充"* && "$ROUTE_OUTPUT" == *"加急方向补充"* && "$ROUTE_OUTPUT" != 选路公共说明* ]] \
  && ok "兜底选择保存到 Agent 源节点，方向补充完整且未覆盖业务产出" || fail "源节点分派结果或产出不对：${ROUTE_OUTPUT}"
SECONDS=0
while :; do
  RUNNING=$(curl -s -b "$JAR" "$RUNTIME" | jq "len([s for s in d.get('activeSteps',[]) if s['status']=='running' and s.get('startedAt')])")
  [ "$RUNNING" -ge 2 ] && break
  # 本项验收目标是系统判断失败后人工恢复，不依赖 mock 延迟制造运行窗口。
  # 响应过快时两路可能已直接成功，由下一步汇合与成功记录证明两路均执行。
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = waiting_human ] && break
  [ "$ST" = failed ] && fail "人工选路后执行失败"
  [ $SECONDS -ge 90 ] && fail "90s 内两路 AI 未运行或完成（running=${RUNNING}）"
  sleep 2
done
ok "人工恢复后两路 AI 已进入执行或快速完成"
step "③ 两路完成后汇合 final"
SECONDS=0
while :; do
  REMAIN=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['nodeRef'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('final_')),'')")
  [ -n "$REMAIN" ] && break
  [ $SECONDS -ge 90 ] && fail "final 未启动"
  sleep 2
done
approve_node final
SECONDS=0
while :; do
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = completed ] && break
  [ "$ST" = failed ] && fail "执行失败"
  [ $SECONDS -ge 60 ] && fail "执行未收口（${ST}）"
  sleep 2
done
assert_execution_children "$ISSUE" agentA_1=success agentB_2=success
ok "真实人工选路恢复并行汇合与子卡验收通过（completed）"
