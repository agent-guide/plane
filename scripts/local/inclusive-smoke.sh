#!/bin/bash
# 真实并行验收：start → lead ∥ customs → final，验证分支等待与汇合语义。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
JAR=/tmp/parallel-smoke-cookies.txt; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"
BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"
STAMP="$(date +%s)"; IDENT="P${STAMP: -6}"; CSRF=""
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
call POST "$BASE/projects/" --json "{\"name\":\"parallel$STAMP\",\"identifier\":\"$IDENT\",\"network\":2}" >/tmp/parallel-p.json
PID=$(jq "d['id']" < /tmp/parallel-p.json); PBASE="$BASE/projects/$PID"
UID_ME=$(curl -s -b "$JAR" "$API/api/users/me/" | jq "d['id']")
call POST "$BASE/agent-teams/" --json "{\"name\":\"parallel-team-$STAMP\",\"objective\":\"parallel\"}" >/tmp/parallel-t.json
TID=$(jq "d['id']" < /tmp/parallel-t.json)
call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"human\",\"role\":\"owner\",\"userId\":\"$UID_ME\",\"sequence\":1}" >/dev/null
call POST "$BASE/agent-teams/$TID/members/" --json "{\"kind\":\"agent\",\"role\":\"worker\",\"agentDefinitionId\":\"agent:orch-v2:chat-employee\",\"sequence\":2}" >/dev/null
call POST "$BASE/agent-teams/$TID/activate/" --json '{}' >/dev/null
call POST "$PBASE/team-bindings/" --json "{\"teamId\":\"$TID\"}" >/dev/null
call POST "$PBASE/workflows/" --json "{\"name\":\"parallel-flow-$STAMP\",\"description\":\"parallel\"}" >/tmp/parallel-w.json
WID=$(jq "d['id']" < /tmp/parallel-w.json)
GRAPH="{\"version\":1,\"nodes\":[{\"id\":\"start\",\"type\":\"human_confirm\",\"position\":{\"x\":80,\"y\":200},\"data\":{\"name\":\"start\",\"message\":\"start\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"lead\",\"type\":\"human_confirm\",\"position\":{\"x\":360,\"y\":80},\"data\":{\"name\":\"lead\",\"message\":\"lead\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"customs\",\"type\":\"human_confirm\",\"position\":{\"x\":360,\"y\":240},\"data\":{\"name\":\"customs\",\"message\":\"customs\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"other\",\"type\":\"human_confirm\",\"position\":{\"x\":360,\"y\":400},\"data\":{\"name\":\"other\",\"message\":\"other\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"final\",\"type\":\"human_confirm\",\"position\":{\"x\":640,\"y\":200},\"data\":{\"name\":\"final\",\"message\":\"final\",\"approverUserIds\":[\"$UID_ME\"]}}],\"edges\":[{\"source\":\"start\",\"target\":\"lead\",\"label\":\"lead\",\"dispatch\":{\"mode\":\"multiple\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"source\":\"start\",\"target\":\"customs\",\"label\":\"customs\",\"dispatch\":{\"mode\":\"multiple\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"source\":\"start\",\"target\":\"other\",\"label\":\"other\",\"dispatch\":{\"mode\":\"multiple\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"source\":\"lead\",\"target\":\"final\"},{\"source\":\"customs\",\"target\":\"final\"},{\"source\":\"other\",\"target\":\"final\"}]}"
call PATCH "$PBASE/workflows/$WID/" --json "{\"draft\":$GRAPH}" >/dev/null
call POST "$PBASE/workflows/$WID/versions/" --json '{}' >/tmp/parallel-v.json
VID=$(jq "d['id']" < /tmp/parallel-v.json)
call POST "$PBASE/workflows/$WID/versions/$VID/publish/" --json '{}' >/dev/null
SECONDS=0
while :; do
  VST=$(curl -s -b "$JAR" "$PBASE/workflows/$WID/" | jq "next((v['status'] for v in d['versions'] if v['id']=='$VID'),'')" 2>/dev/null || echo "")
  [ "$VST" = "published" ] && break
  [ $SECONDS -ge 120 ] && fail "发布未收口"
  sleep 3
done
call PATCH "$PBASE/team-bindings/" --json "{\"workflowVersionId\":\"$VID\"}" >/dev/null
call POST "$PBASE/issues/" --json "{\"name\":\"parallel-$STAMP\",\"description_html\":\"<p>parallel</p>\",\"priority\":\"medium\"}" >/tmp/parallel-i.json
ISSUE=$(jq "d['id']" < /tmp/parallel-i.json)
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
step "② 多选命中两路同时等待"
approve_node start '["lead","customs"]'
SECONDS=0
while :; do
  COUNT=$(curl -s -b "$JAR" "$RUNTIME" | jq "len(d.get('pendingApprovals',[]))")
  [ "$COUNT" = 2 ] && break
  [ $SECONDS -ge 60 ] && fail "未出现两路并行等待"
  sleep 2
done
ok "lead / customs 同时在等待"
SKIPPED=$(curl -s -b "$JAR" "$RUNTIME" | jq "any((e.get('nodeKey') or '').startswith('other_') and e.get('status')=='skipped' for seg in d.get('executions',[]) for e in seg.get('timeline',[]))")
[ "$SKIPPED" = "True" ] || fail "未选中的 other 分支未被跳过"
ok "未选中的 other 分支已跳过"
if [ "${STOP_AFTER_PARALLEL:-0}" = 1 ]; then
  echo "$PBASE/work-items/$ISSUE" > /tmp/parallel-ui-target.txt
  exit 0
fi
approve_node lead
sleep 5
COUNT=$(curl -s -b "$JAR" "$RUNTIME" | jq "len(d.get('pendingApprovals',[]))")
[ "$COUNT" = 1 ] || fail "lead 后应只剩 customs 待确认（实际 $COUNT）"
REMAIN=$(curl -s -b "$JAR" "$RUNTIME" | jq "d['pendingApprovals'][0]['nodeRef']")
case "$REMAIN" in customs_*) ok "lead 通过后 customs 仍等待，final 未启动" ;; *) fail "剩余确认节点错误：$REMAIN" ;; esac
step "③ customs 后汇合 final"
approve_node customs
SECONDS=0
while :; do
  REMAIN=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['nodeRef'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('final_')),'')")
  [ -n "$REMAIN" ] && break
  [ $SECONDS -ge 60 ] && fail "final 未启动"
  sleep 2
done
approve_node final
SECONDS=0
while :; do
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = completed ] && { ok "真实并行汇合验收通过（completed）"; exit 0; }
  [ "$ST" = failed ] && fail "执行失败"
  [ $SECONDS -ge 60 ] && fail "执行未收口（${ST}）"
  sleep 2
done
