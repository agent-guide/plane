#!/bin/bash
# 阿里云编排栈一键体检（只读，不改任何状态）—— 服务器 ops 下执行。
# 沉淀 2026-11-27~12-02 全部排障结论：每个检查项都对应一个实证踩过的坑。
#
#   bash scripts/verify-aliyun.sh            # 全量体检（约 1-2 分钟）
#   bash scripts/verify-aliyun.sh --quick    # 只跑秒级检查（跳过换票/发布链深检）
set -uo pipefail

QUICK="${1:-}"
PASS=0; FAIL=0; WARN=0
ok()   { echo "  ✔ $1"; PASS=$((PASS+1)); }
bad()  { echo "  ✘ $1"; FAIL=$((FAIL+1)); }
warn() { echo "  ⚠ $1"; WARN=$((WARN+1)); }
section() { echo ""; echo "== [${1:-?}] ${2:-} =="; }

export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_NAME:-unix:path=$XDG_RUNTIME_DIR/bus}"

section 1 "容器全貌（应 11 自有 + 5 基础设施，全 Up）"
_total=$(podman ps --format '{{.Names}}' | wc -l | tr -d ' ')
_up=$(podman ps --format '{{.Status}}' | grep -c "^Up" || true)
for c in plane-api plane-worker plane-celery-worker plane-web plane-redis \
         airflow-api airflow-scheduler airflow-dag-processor \
         url-mcp doc-mcp platform-tools-mcp; do
  podman ps --format '{{.Names}} {{.Status}}' | grep -q "^$c Up" && ok "$c" || bad "$c 未运行"
done
[ "$_total" = "16" ] && ok "容器总数 16" || warn "容器总数 $_total（16 为预期；多=有遗留，少=有缺员）"
# quadlet 目录镜像：systemd 目录无仓库外文件（airflow-worker 残留坑）
for f in ~/.config/containers/systemd/*.container; do
  n=$(basename "$f")
  [ -f "/opt/plane/scripts/quadlet/$n" ] || bad "遗留单元：$n（仓库已无此文件）"
done
ok "quadlet 目录镜像检查完成"

section 2 "探活（六项）"
probe() { for _ in $(seq 1 30); do eval "$2" >/dev/null 2>&1 && { ok "$1"; return; }; sleep 2; done; bad "$1"; }
probe "redis PONG"       "podman exec plane-redis redis-cli ping | grep -q PONG"
probe "plane api 18101"  "curl -sf -o /dev/null http://127.0.0.1:18101/api/instances/"
probe "plane-web 19100"  "curl -sf -o /dev/null http://127.0.0.1:19100/"
probe "airflow 18090"    "curl -sf -o /dev/null http://127.0.0.1:18090/api/v2/monitor/health"
probe "url-mcp 8624"     "curl -sf http://127.0.0.1:8624/health | grep -q url_reader"
probe "doc-mcp 8625"     "curl -sf http://127.0.0.1:8625/health | grep -q parse_document"
# celery 探活两段式（12-02 定稿）：进程在=已部署运行，ping 只是注册确认。
# 冷启动期（import 几十个任务+连 broker）inspect ping 常超窗口——先确认进程
# 活着（永远秒回），ping 失败只降级为警告而非失败，杜绝"worker 健康但报 ✘"
# 进程检查：容器最小镜像无 ps/pgrep——用 /proc 扫 cmdline（可移植做法）
if podman exec plane-celery-worker sh -c 'for d in /proc/[0-9]*/cmdline; do tr "\0" " " < "$d" 2>/dev/null | grep -q "celery.*worker" && exit 0; done; exit 1' 2>/dev/null; then
  if podman exec plane-celery-worker celery -A plane inspect ping 2>/dev/null | grep -q pong; then
    ok "celery worker（ping 已注册）"
  else
    warn "celery worker 进程在但 ping 未响应（冷启动注册中，稍后自愈；消费不受影响）"
  fi
else
  bad "celery worker 进程不存在"
fi

[ -n "$QUICK" ] && { echo ""; echo "快捷模式：跳过深检。✘$FAIL ⚠$WARN ✔$PASS"; exit 0; }

section 3 "Airflow 链路（鉴权/发布/解析——本次踩坑最重灾区）"
# 3.1 换票（用户名密码 → JWT）
TOKEN=$(podman exec plane-api python -c "
import os, json, urllib.request
req = urllib.request.Request(os.environ['ORCHESTRATION_AIRFLOW_BASE_URL'].rstrip('/') + '/auth/token', method='POST',
    data=json.dumps({'username': os.environ['ORCHESTRATION_AIRFLOW_USERNAME'], 'password': os.environ['ORCHESTRATION_AIRFLOW_PASSWORD']}).encode(),
    headers={'Content-Type': 'application/json'})
print(json.load(urllib.request.urlopen(req, timeout=10)).get('access_token',''))" 2>/dev/null)
[ -n "$TOKEN" ] && ok "换票成功（凭据与 SimpleAuthManager 密码一致）" || bad "换票失败——检查 secret 与 /opt/plane/airflow-passwords.json 是否一致"
# 3.2 密码文件三属性（持久化/属主/可写——挂卷+权限坑）
_pf=/opt/plane/airflow-passwords.json
[ -f "$_pf" ] && ok "密码文件已持久化到宿主机" || bad "密码文件不在宿主机（容器重建会重置）"
podman exec airflow-api sh -c 'test -w /opt/airflow/simple_auth_manager_passwords.json.generated' \
  && ok "容器内密码文件可写（a+ 需求）" || bad "密码文件容器内不可写——api-server 会崩溃循环"
# 3.3 dag-processor 活性 + dags_folder 挂载一致
podman exec airflow-dag-processor ls /opt/airflow/dags/ >/dev/null 2>&1 \
  && ok "processor 可见共享 DAG 目录" || bad "processor 挂载断开"
_host=$(ls /opt/plane/airflow-dags 2>/dev/null | grep -c '^wf_' || echo 0)
_af=$(podman exec airflow-api curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8080/api/v2/dags" 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin).get('total_entries',0))" 2>/dev/null)
[ "$_host" = "$_af" ] && ok "DAG 文件数($_host) = 入库数($_af)——解析链一致" \
  || warn "DAG 文件 $_host 个但入库 $_af 个（等扫描周期或查 import-errors）"

section 4 "plane↔airflow 执行链"
# 4.1 传感器回调 env（缺它 13 秒失败）
_cb=$(podman exec airflow-api printenv ORCHESTRATION_INTERNAL_BASE_URL 2>/dev/null)
[ -n "$_cb" ] && ok "传感器回调地址已配（$_cb）" || bad "airflow 缺 ORCHESTRATION_INTERNAL_BASE_URL"
# 4.2 执行 API 指向（缺它 task_runner 连 localhost 秒败）
_ex=$(podman exec airflow-scheduler printenv AIRFLOW__CORE__EXECUTION_API_SERVER_URL 2>/dev/null)
[ -n "$_ex" ] && ok "执行 API 指向已配（$_ex）" || bad "scheduler 缺 EXECUTION_API_SERVER_URL"
# 4.3 JWT 密钥固化（缺它 airflow 重启后全 403）
podman exec airflow-api printenv AIRFLOW__API_AUTH__JWT_SECRET >/dev/null 2>&1 \
  && ok "JWT 签名密钥已固化" || bad "JWT 密钥未固化（airflow 重启会随机重生成）"

section 5 "数据与附件链"
# 5.1 附件 URL 生成（attachment-url-pipeline §2.2：presigned URL 替代文本解析）
_r=$(podman exec plane-api python manage.py shell -c "
from plane.db.models import FileAsset
from plane.orchestration.execution_context import _asset_url_line
a = FileAsset.objects.filter(is_uploaded=True).order_by('-created_at').first()
print(_asset_url_line(a)[:120] if a else '无附件可测')" 2>/dev/null | tail -1)
echo "$_r" | grep -q "暂不可访问" && bad "附件 URL 生成失败（查 AWS_S3_ENDPOINT_URL/桶）" \
  || { [ -n "$_r" ] && ok "附件 URL 正常：$(echo "$_r" | cut -c1-60)…"; } || warn "无已上传附件，跳过"
# 5.2 minio 桶/权限
podman exec plane-api printenv AWS_S3_BUCKET_NAME >/dev/null 2>&1 \
  && podman run --rm --secret plane-minio-secret,type=mount -v /tmp:/o docker.io/library/alpine \
     sh -c 'exit 0' 2>/dev/null
mc ls local/plane-uploads >/dev/null 2>&1 && ok "minio 桶 plane-uploads 存在" || warn "mc 不可用或桶缺失，人工核"
# 5.3 agent 目录（agwmngr 集成——token 尾换行坑）
_t=$(podman exec plane-api printenv AGWMNGR_TENANT_TOKEN 2>/dev/null)
case "$_t" in *$'\n'*|"") bad "租户 token 为空或含尾换行";; *) ok "租户 token 已注入（无尾换行）";; esac

section 6 "env 键完整性（漂移防线）"
for _pair in api:aliyun-api airflow:airflow; do
  _n="${_pair%%:*}"; _t="${_pair##*:}"
  _miss=$(comm -23 \
    <(grep -oE '^[A-Z_][A-Z0-9_]*=' /opt/plane/scripts/env/$_t.env.example 2>/dev/null | sort -u) \
    <(grep -oE '^[A-Z_][A-Z0-9_]*=' /opt/plane/env/$_n.env 2>/dev/null | sort -u) | tr -d '=')
  [ -z "$_miss" ] && ok "$_n.env 键齐" || warn "$_n.env 缺模板键：$(echo $_miss)"
done

section 7 "版本与卫生"
_v=$(cat /opt/plane/DEPLOYED 2>/dev/null)
[ -n "$_v" ] && ok "部署版本：$_v" || bad "DEPLOYED 文件缺失"

section 8 "直调凭据（VK 到期预警）"
# 查 DirectCallCredential 表：到期天数 + 绑定存在性
# 过期 → ✘（直调已断）；<7 天 → ⚠（请轮换）；正常 → ✔ 剩余天数
_vk_info=$(podman exec plane-api python manage.py shell -c "
from plane.orchestration.models import DirectCallCredential
from django.utils import timezone as dj_tz
from datetime import timedelta
rows = DirectCallCredential.objects.exclude(expires_at__isnull=True)
if not rows.exists():
    print('NO_CRED')
else:
    nearest = min(r.expires_at for r in rows)
    days = (nearest - dj_tz.now()).days
    print(f'{days}|{nearest.strftime(\"%Y-%m-%d\")}')
" 2>/dev/null | tail -1)
case "$_vk_info" in
  NO_CRED|"")
    warn "无 VK 凭据记录（直调未使用或凭据未领取）" ;;
  *)
    _vk_days="${_vk_info%%|*}"
    _vk_date="${_vk_info##*|}"
    if [ "$_vk_days" -le 0 ]; then
      bad "VK 已过期（到期 $_vk_date）——直调已断，请管理员立即轮换"
    elif [ "$_vk_days" -le 7 ]; then
      warn "VK 将于 ${_vk_days} 天后到期（$_vk_date）——请管理员提前轮换"
    else
      ok "VK 凭据有效期剩 ${_vk_days} 天（到期 $_vk_date）"
    fi ;;
esac
_dir=$(cd /opt/plane && git rev-parse --short HEAD 2>/dev/null)
[ "$_v" = "$_dir" ] && ok "工作区与部署版本一致" || warn "工作区($_dir) ≠ 部署($_v)——有未部署变更"
_rec=$(podman system df 2>/dev/null | awk '/^Images/{gsub(/[^0-9]/,"",$5); print $5}' )
_disk=$(df -h / | awk 'NR==2{print $5}')
[ -n "$_disk" ] && ok "磁盘使用：$_disk" || true

echo ""
echo "================ 体检报告 ================"
echo "  ✔ 通过 $PASS   ⚠ 警告 $WARN   ✘ 失败 $FAIL"
[ "$FAIL" = "0" ] && echo "  结论：全绿，栈健康" || echo "  结论：存在失败项，按上面 ✘ 逐个处理"
echo "=========================================="
exit $FAIL
