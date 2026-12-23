#!/bin/bash
# 真实 AI 并行验收：start → agentA ∥ agentB → final，验证同执行双 turn 并行。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
JAR=/tmp/parallel-smoke-cookies.txt; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"
BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"
STAMP="$(date +%s)"; IDENT="B${STAMP: -6}"; CSRF=""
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
call POST "$BASE/projects/" --json "{\"name\":\"parallel$STAMP\",\"identifier\":\"$IDENT\",\"network\":2}" >/tmp/dispatch-p.json
PID=$(jq "d['id']" < /tmp/dispatch-p.json); PBASE="$BASE/projects/$PID"
UID_ME=$(curl -s -b "$JAR" "$API/api/users/me/" | jq "d['id']")
call POST "$BASE/agent-teams/" --json "{\"name\":\"dispatch-team-$STAMP\",\"objective\":\"parallel\"}" >/tmp/dispatch-t.json
TID=$(jq "d['id']" < /tmp/dispatch-t.json)
call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"human\",\"role\":\"owner\",\"userId\":\"$UID_ME\",\"sequence\":1}" >/dev/null
call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"agent\",\"role\":\"worker\",\"agentDefinitionId\":\"agent:orch-v2:chat-employee\",\"sequence\":2}" >/dev/null
call POST "$BASE/agent-teams/$TID/activate/" --json '{}' >/dev/null
call POST "$PBASE/team-bindings/" --json "{\"teamId\":\"$TID\"}" >/dev/null
call POST "$PBASE/workflows/" --json "{\"name\":\"dispatch-flow-$STAMP\",\"description\":\"parallel\"}" >/tmp/dispatch-w.json
WID=$(jq "d['id']" < /tmp/dispatch-w.json)
GRAPH="{\"version\":1,\"nodes\":[{\"id\":\"start\",\"type\":\"human_confirm\",\"position\":{\"x\":0,\"y\":200},\"data\":{\"name\":\"start\",\"message\":\"start\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"agentA\",\"type\":\"agent\",\"position\":{\"x\":250,\"y\":100},\"data\":{\"name\":\"agentA\",\"prompt\":\"只回答四个字：冒烟通过\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"agentB\",\"type\":\"agent\",\"position\":{\"x\":250,\"y\":300},\"data\":{\"name\":\"agentB\",\"prompt\":\"只回答四个字：冒烟通过\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"merge\",\"type\":\"human_confirm\",\"position\":{\"x\":500,\"y\":200},\"data\":{\"name\":\"merge\",\"message\":\"merge\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"chosen\",\"type\":\"human_confirm\",\"position\":{\"x\":750,\"y\":100},\"data\":{\"name\":\"chosen\",\"message\":\"chosen\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"other\",\"type\":\"human_confirm\",\"position\":{\"x\":750,\"y\":300},\"data\":{\"name\":\"other\",\"message\":\"other\",\"approverUserIds\":[\"$UID_ME\"]}}],\"edges\":[{\"source\":\"start\",\"target\":\"agentA\",\"label\":\"lead\",\"dispatch\":{\"mode\":\"multiple\"}},{\"source\":\"start\",\"target\":\"agentB\",\"label\":\"customs\",\"dispatch\":{\"mode\":\"multiple\"}},{\"source\":\"agentA\",\"target\":\"merge\"},{\"source\":\"agentB\",\"target\":\"merge\"},{\"source\":\"merge\",\"target\":\"chosen\",\"label\":\"冒烟通过\",\"dispatch\":{\"mode\":\"single\"}},{\"source\":\"merge\",\"target\":\"other\",\"label\":\"备用\",\"dispatch\":{\"mode\":\"single\"}}]}"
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
  local node=$1 selected=${2:-} aid payload
  SECONDS=0
  while :; do
    aid=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['id'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('${node}_')),'')")
    [ -n "$aid" ] && break
    [ $SECONDS -ge 60 ] && fail "60s 内未出现节点 $node 的待确认单"
    sleep 2
  done
  payload='{"decision":"approved"}'
  [ -n "$selected" ] && payload="{\"decision\":\"approved\",\"selectedBranches\":$selected}"
  call POST "$BASE/agent-teams/approvals/$aid/" --json "$payload" >/dev/null
  ok "$node 已确认"
}
step "② 第一次多选，两路上游并行后汇合"
approve_node start '["lead","customs"]'
approve_node merge '["冒烟通过"]'
step "③ 汇合后第二次单选，只执行 chosen"
approve_node chosen
SECONDS=0
while :; do
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = completed ] && break
  [ "$ST" = failed ] && fail "连续分派执行失败"
  [ $SECONDS -ge 60 ] && fail "执行未收口（${ST}）"
  sleep 2
done
RUNTIME_JSON=$(curl -s -b "$JAR" "$RUNTIME")
SKIPPED=$(printf '%s' "$RUNTIME_JSON" | jq "any((e.get('nodeKey') or '').startswith('other_') and e.get('status')=='skipped' for seg in d.get('executions',[]) for e in seg.get('timeline',[]))")
[ "$SKIPPED" = "True" ] || fail "第二次单选未跳过 other"
ok "多上游汇合后再次分派、连续分派与单选剪枝验收通过（completed）"
