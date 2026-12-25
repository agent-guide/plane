#!/bin/bash
# 真实 AI 并行验收：start → agentA ∥ agentB → final，验证同执行双 turn 并行。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
JAR=/tmp/parallel-smoke-cookies.txt; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"
BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"
STAMP="$(date +%s)"; IDENT="C${STAMP: -6}"; CSRF=""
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
GRAPH="{\"version\":1,\"nodes\":[{\"id\":\"start\",\"type\":\"human_confirm\",\"position\":{\"x\":80,\"y\":200},\"data\":{\"name\":\"start\",\"message\":\"start\",\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"work\",\"type\":\"agent\",\"position\":{\"x\":360,\"y\":200},\"data\":{\"name\":\"崩溃恢复\",\"prompt\":\"崩溃恢复验收\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"final\",\"type\":\"human_confirm\",\"position\":{\"x\":640,\"y\":200},\"data\":{\"name\":\"final\",\"message\":\"final\",\"approverUserIds\":[\"$UID_ME\"]}}],\"edges\":[{\"source\":\"start\",\"target\":\"work\"},{\"source\":\"work\",\"target\":\"final\"}]}"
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
step "② AI 执行中 SIGKILL Airflow 三进程"
approve_node start
SECONDS=0
while :; do
  RUNNING=$(curl -s -b "$JAR" "$RUNTIME" | jq "len([s for s in d.get('activeSteps',[]) if (s.get('key') or '').startswith('work_') and s['status']=='running' and s.get('startedAt')])")
  [ "$RUNNING" = 1 ] && break
  [ $SECONDS -ge 60 ] && fail "AI 未进入执行"
  sleep 1
done
AF_PIDS="$(pgrep -f '[a]irflow api-server' || true) $(pgrep -f '[a]irflow dag-processor' || true) $(pgrep -f '[a]irflow scheduler' || true)"
[ -n "${AF_PIDS// /}" ] || fail "Airflow 进程不存在"
kill -9 $AF_PIDS
ok "Airflow 三进程已在真实执行中 SIGKILL"
step "③ 重启 Airflow，等待任务/传感器恢复"
export AIRFLOW_HOME=$AIRFLOW_HOME_DIR
export AIRFLOW__DATABASE__SQL_ALCHEMY_CONN="sqlite:///$AIRFLOW_HOME_DIR/airflow.db"
export AIRFLOW__CORE__EXECUTOR=LocalExecutor
export AIRFLOW__CORE__DAGS_FOLDER=/tmp/agent-team-dags
export AIRFLOW__API__BASE_URL="http://127.0.0.1:$AIRFLOW_PORT"
export ORCHESTRATION_INTERNAL_BASE_URL="http://127.0.0.1:$API_PORT"
export ORCHESTRATION_INTERNAL_TOKEN="$ORCH_TOKEN"
AF="$AIRFLOW_HOME_DIR/.venv/bin/airflow"
nohup "$AF" api-server --port $AIRFLOW_PORT >>/tmp/af-api.log 2>&1 &
nohup "$AF" dag-processor >>/tmp/af-dagproc.log 2>&1 &
nohup "$AF" scheduler >>/tmp/af-sched.log 2>&1 &
SECONDS=0
until curl -s "http://127.0.0.1:$AIRFLOW_PORT/api/v2/monitor/health" | grep -q 'healthy\|ok'; do
  [ $SECONDS -ge 60 ] && fail "Airflow 重启失败"
  sleep 2
done
SECONDS=0
while :; do
  REMAIN=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['nodeRef'] for a in d.get('pendingApprovals',[]) if a['nodeRef'].startswith('final_')),'')")
  [ -n "$REMAIN" ] && break
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = failed ] && fail "崩溃后执行失败"
  [ $SECONDS -ge 240 ] && fail "240s 内未从 Airflow 崩溃恢复"
  sleep 3
done
ok "同一执行已自动恢复到 final，未重跑起始人工节点"
approve_node final
SECONDS=0
while :; do
  ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
  [ "$ST" = completed ] && { ok "真实 Airflow 崩溃恢复验收通过（completed）"; exit 0; }
  [ "$ST" = failed ] && fail "执行失败"
  [ $SECONDS -ge 60 ] && fail "执行未收口（$ST）"
  sleep 2
done
