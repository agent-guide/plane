#!/bin/bash
# 固定项目真实验收：Agent 自动分派直接成功，或无分派普通全分支执行。
set -euo pipefail
cd "$(dirname "$0")"
source lib/common.sh
MODE="${MODE:-single}"; [[ "$MODE" = single || "$MODE" = multiple || "$MODE" = none ]] || fail "MODE=single|multiple|none"
PID="${FIXED_PROJECT_ID:?必须复用固定项目}"; TID="${FIXED_TEAM_ID:?必须复用固定团队}"
JAR="/tmp/dispatch-auto-${MODE}-cookies.txt"; rm -f "$JAR"
API="http://127.0.0.1:$API_PORT"; BASE="$API/api/workspaces/$PLANE_WORKSPACE_SLUG"; PBASE="$BASE/projects/$PID"; CSRF=""
call() { local m=$1 u=$2 body="${3:-}"; local out; out=$(mktemp); local code; code=$(curl -s -o "$out" -w '%{http_code}' -b "$JAR" -c "$JAR" -X "$m" "$u" -H 'Content-Type: application/json' -H "X-CSRFToken: $CSRF" -H "Referer: http://localhost:$WEB_PORT/" --data "$body"); if [[ "$code" != 2* ]]; then cat "$out" >&2; rm -f "$out"; fail "HTTP $code $m $u"; fi; cat "$out"; rm -f "$out"; }
jq() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }
CSRF=$(curl -s -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
curl -s -o /dev/null -b "$JAR" -c "$JAR" -X POST "$API/auth/sign-in/" -H "X-CSRFToken: $CSRF" -H 'Referer: http://localhost:3000/' --data-urlencode "email=$PLANE_ADMIN_EMAIL" --data-urlencode "password=$PLANE_ADMIN_PASSWORD"
CSRF=$(curl -s -b "$JAR" -c "$JAR" "$API/auth/get-csrf-token/" | jq "d['csrf_token']")
UID_ME=$(curl -s -b "$JAR" "$API/api/users/me/" | jq "d['id']")
if [ "${FIXED_VERSION_ID:-}" ]; then
  WID="${FIXED_WORKFLOW_ID:?复用版本必须同时提供 FIXED_WORKFLOW_ID}"
  VID="$FIXED_VERSION_ID"
else
  call POST "$PBASE/workflows/" "{\"name\":\"auto-dispatch-$MODE-$(date +%s)\"}" >/tmp/dispatch-auto-w.json
  WID=$(jq "d['id']" < /tmp/dispatch-auto-w.json)
fi
if [ "$MODE" = none ]; then
  EDGE1='{"source":"start","target":"a"}'; EDGE2='{"source":"start","target":"b"}'
else
  DISPATCH="{\"mode\":\"$MODE\",\"approverUserIds\":[\"$UID_ME\"]}"
  [ "${CRASH:-}" = dispatch ] && DISPATCH="{\"mode\":\"$MODE\",\"prompt\":\"崩溃恢复时保留业务产出\",\"approverUserIds\":[\"$UID_ME\"]}"
  [ "${RESUME:-}" = 1 ] && DISPATCH="{\"mode\":\"$MODE\",\"prompt\":\"分派失败后续跑\",\"approverUserIds\":[\"$UID_ME\"]}"
  EDGE1="{\"source\":\"start\",\"target\":\"a\",\"label\":\"处理完成。\",\"dispatch\":$DISPATCH}"
  EDGE2="{\"source\":\"start\",\"target\":\"b\",\"label\":\"其他\",\"dispatch\":$DISPATCH}"
fi
GRAPH="{\"version\":1,\"nodes\":[{\"id\":\"start\",\"type\":\"agent\",\"data\":{\"name\":\"自动分派源\",\"prompt\":\"只回答四个字：处理完成\",\"expertId\":\"agent:orch-v2:chat-employee\"}},{\"id\":\"a\",\"type\":\"human_confirm\",\"data\":{\"name\":\"选中分支\",\"message\":\"a\",\"childIssue\":true,\"approverUserIds\":[\"$UID_ME\"]}},{\"id\":\"b\",\"type\":\"human_confirm\",\"data\":{\"name\":\"其他分支\",\"message\":\"b\",\"childIssue\":true,\"approverUserIds\":[\"$UID_ME\"]}}],\"edges\":[$EDGE1,$EDGE2]}"
if [ -z "${FIXED_VERSION_ID:-}" ]; then
  call PATCH "$PBASE/workflows/$WID/" "{\"draft\":$GRAPH}" >/dev/null
  call POST "$PBASE/workflows/$WID/versions/" '{}' >/tmp/dispatch-auto-v.json
  VID=$(jq "d['id']" < /tmp/dispatch-auto-v.json); call POST "$PBASE/workflows/$WID/versions/$VID/publish/" '{}' >/dev/null
  SECONDS=0; while :; do VST=$(curl -s -b "$JAR" "$PBASE/workflows/$WID/" | jq "next((v['status'] for v in d['versions'] if v['id']=='$VID'),'')"); [ "$VST" = published ] && break; [ $SECONDS -ge 240 ] && fail "发布未收口"; sleep 3; done
fi
call PATCH "$PBASE/team-bindings/" "{\"workflowVersionId\":\"$VID\"}" >/dev/null
call POST "$PBASE/issues/" "{\"name\":\"auto-$MODE-$(date +%s)\"}" >/tmp/dispatch-auto-i.json
ISSUE=$(jq "d['id']" < /tmp/dispatch-auto-i.json); RUNTIME="$PBASE/work-items/$ISSUE/runtime/"
if [ "${RESUME:-}" = 1 ]; then
  [ "$MODE" = single ] || fail "RESUME 对照使用 MODE=single"
  rm -f /tmp/mock-resume-allow
  SECONDS=0
  while :; do
    ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''")
    [ "$ST" = failed ] && break
    [ $SECONDS -ge 120 ] && fail "分派受控失败未收口：$ST"
    sleep 2
  done
  : > /tmp/mock-resume-allow
  call POST "$PBASE/executions/start/" "{\"issueId\":\"$ISSUE\",\"mode\":\"resume\"}" >/tmp/dispatch-auto-resume.json
  ok "分派失败终态后已从同一工作卡受控续跑"
fi
if [ "${CRASH:-}" = dispatch ]; then
  MARKER="/tmp/dispatch-crash-${ISSUE}.txt"; rm -f "$MARKER"
  (
    SECONDS=0
    while :; do
      ACTIVE=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "from plane.orchestration.models import NodeRuntimeRecord; r=NodeRuntimeRecord.objects.filter(execution__issue_id='$ISSUE',node_key='start_0').first(); print((r.result.get('dispatch') or {}).get('status') if r else '')" 2>/dev/null | tail -1)
      if [ "$ACTIVE" = running ]; then
        WORKER=$(pgrep -f '[p]rocrastinate_worker.py' || true)
        if [ -n "$WORKER" ]; then
          printf 'dispatch running before SIGKILL\n' > "$MARKER"
          kill "$WORKER"
          sleep 2
          (cd "$API_DIR" && set -a && source .env && set +a && export DJANGO_SETTINGS_MODULE=plane.settings.local && PATH="$HOME/.local/bin:$PATH" nohup .venv/bin/python procrastinate_worker.py >>/tmp/plane-worker.log 2>&1 &)
          exit 0
        fi
      fi
      [ $SECONDS -ge 90 ] && exit 1
      sleep 0.5
    done
  ) & WATCHER=$!
  trap 'kill "$WATCHER" 2>/dev/null || true' EXIT
fi
SECONDS=0; LIMIT=90; [ "${CRASH:-}" = dispatch ] && LIMIT=240; while :; do COUNT=$(curl -s -b "$JAR" "$RUNTIME" | jq "len(d.get('pendingApprovals',[]))"); [ "$COUNT" -ge 1 ] && break; ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''"); [ "$ST" = failed ] && fail "执行失败"; [ $SECONDS -ge $LIMIT ] && fail "${LIMIT}s 内无待确认分支"; sleep 2; done
if [ "$MODE" = single ]; then [ "$COUNT" = 1 ] && ok "自动单选只开启一个分支" || fail "自动单选开启了 $COUNT 个分支"; fi
if [ "$MODE" = multiple ]; then [ "$COUNT" = 2 ] && ok "自动多选同时开启两个分支" || fail "自动多选开启了 $COUNT 个分支"; fi
if [ "$MODE" = none ]; then [ "$COUNT" = 2 ] && ok "无分派节点完成后两个普通分支全部启动" || fail "普通分支数量为 $COUNT"; fi
IDS=$(curl -s -b "$JAR" "$RUNTIME" | jq "' '.join([a['id'] for a in d.get('pendingApprovals',[])])")
if [ "${REDO:-}" ]; then
  [ "$MODE" = single ] || fail "REDO 对照使用 MODE=single"
  [ "$REDO" = content ] || [ "$REDO" = dispatch ] || fail "REDO=content|dispatch"
  BEFORE=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "import json; from plane.orchestration.models import NodeRuntimeRecord; r=NodeRuntimeRecord.objects.get(execution__issue_id='$ISSUE',node_key='start_0'); print(json.dumps([r.attempt,r.result.get('output'),r.result.get('dispatch',{}).get('attempt')],ensure_ascii=False))" 2>/dev/null | tail -1)
  FIRST_AID=$(printf '%s' "$IDS" | cut -d' ' -f1)
  ACTION=redo_content; [ "$REDO" = dispatch ] && ACTION=redispatch
  call POST "$BASE/agent-teams/approvals/$FIRST_AID/" "{\"decision\":\"rejected\",\"reason\":\"重做对照\",\"targetNodeRef\":\"start_0\",\"redoAction\":\"$ACTION\"}" >/dev/null
  NEW_AID=""; SECONDS=0
  while :; do NEW_AID=$(curl -s -b "$JAR" "$RUNTIME" | jq "next((a['id'] for a in d.get('pendingApprovals',[]) if a['id']!='$FIRST_AID'),'')"); [ -n "$NEW_AID" ] && break; [ $SECONDS -ge 90 ] && fail "重做后未重新生成确认单"; sleep 2; done
  AFTER=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "import json; from plane.orchestration.models import NodeRuntimeRecord,ExecutionRerun; e=ExecutionRerun.objects.order_by('-created_at').first(); r=NodeRuntimeRecord.objects.get(execution__issue_id='$ISSUE',node_key='start_0'); print(json.dumps([r.attempt,r.result.get('output'),r.result.get('dispatch',{}).get('attempt'),e.kind],ensure_ascii=False))" 2>/dev/null | tail -1)
  if [ "$REDO" = dispatch ]; then
    python3 -c 'import json,sys; before=json.loads(sys.argv[1]); after=json.loads(sys.argv[2]); assert after[0] == before[0], "业务轮次变化"; assert after[1] == before[1], "业务产出变化"; assert after[2] > before[2], "分派序号未推进"; assert after[3] == "redispatch", "操作类型错误"' "$BEFORE" "$AFTER" \
      && ok "仅重新分派：业务轮次与产出不变，分派序号推进，操作类型正确" || fail "仅分派重做事实不符：before=$BEFORE after=$AFTER"
  else
    BEFORE_ATTEMPT=$(printf '%s' "$BEFORE" | python3 -c 'import json,sys;print(json.load(sys.stdin)[0])')
    AFTER_ATTEMPT=$(printf '%s' "$AFTER" | python3 -c 'import json,sys;print(json.load(sys.stdin)[0])')
    [ "$AFTER_ATTEMPT" -gt "$BEFORE_ATTEMPT" ] && [[ "$AFTER" == *'"redo"'* ]] && ok "内容重做：业务轮次推进且操作类型正确" || fail "内容重做未推进业务轮次：before=$BEFORE after=$AFTER"
  fi
  IDS=$(curl -s -b "$JAR" "$RUNTIME" | jq "' '.join([a['id'] for a in d.get('pendingApprovals',[])])")
fi
for AID in $IDS; do call POST "$BASE/agent-teams/approvals/$AID/" '{"decision":"approved"}' >/dev/null; done
SECONDS=0; while :; do ST=$(curl -s -b "$JAR" "$RUNTIME" | jq "d.get('businessStatus') or ''"); [ "$ST" = completed ] && break; [ "$ST" = failed ] && fail "执行失败"; [ $SECONDS -ge $LIMIT ] && fail "执行未收口 $ST"; sleep 2; done
if [ "${RESUME:-}" = 1 ]; then
  RECOVERED=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "from plane.orchestration.models import WorkItemExecution; e=WorkItemExecution.objects.filter(issue_id='$ISSUE').order_by('-created_at').first(); r=e.node_records.get(node_key='start_0'); print(r.attempt, r.result.get('output'), r.result.get('dispatch',{}).get('status'))" 2>/dev/null | tail -1)
  [[ "$RECOVERED" == 1\ 处理完成。\ success ]] && ok "断点续跑只续分派，业务轮次未增加且产出保留" || fail "续跑业务事实不对：$RECOVERED"
fi
if [ "${CRASH:-}" = dispatch ]; then
  [ -s "$MARKER" ] || fail "未捕获到分派中的 worker 崩溃窗口"
  RECOVERED=$(cd "$API_DIR" && set -a && source .env && set +a && .venv/bin/python manage.py shell -c "from plane.orchestration.models import NodeRuntimeRecord; r=NodeRuntimeRecord.objects.get(execution__issue_id='$ISSUE',node_key='start_0'); print(r.attempt, r.result.get('output'), r.result.get('businessCompletedAt'))" 2>/dev/null | tail -1)
  [[ "$RECOVERED" == 1\ 处理完成。* ]] && ok "worker 分派中崩溃后恢复，业务轮次与产出保持" || fail "崩溃恢复后业务事实不对：$RECOVERED"
fi
# 单选是互斥分支而非并行区域，编译器会移除子卡开关；多选和普通并行必须有真实子卡。
if [ "$MODE" = single ]; then
  assert_execution_children "$ISSUE"
else
  assert_execution_children "$ISSUE" a_1=success b_2=success
fi
ok "MODE=$MODE 真实链完成（project=${PID} issue=${ISSUE}）"
