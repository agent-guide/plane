#!/usr/bin/env bash
# 阿里云 plane 编排栈一体化部署 —— 服务器上执行，一条命令发完。
# 设计 docs/v2/aliyun-plane-stack-deploy-plan.md（§六/§七）。
#
#   bash scripts/deploy-aliyun.sh [commit短hash|分支名]   # 缺省=分支最新
#
# 首次点火（bootstrap 例外，仅一次，runbook §六）：
#   cd /opt && git clone https://github.com/agent-guide/plane.git && cd plane
#
# 纪律与 deploy-v2.sh 同源：幂等可重放、fail-fast 探活中止、
# 镜像 tag=commit 短 hash（版本可追溯可回滚）、DEPLOYED 留档。
set -euo pipefail
# 自更新守卫（哈希判据）：脚本随仓库部署、[1] 检出可能更新自身，而 bash
# 已把旧版读进内存——"打新版号跑旧代码"。启动记自身哈希，[1] 后不一致则
# exec 换新版重跑（REEXEC 标记防循环；exec 保留环境）。
SELF_HASH_START="$(sha256sum "$0" | cut -d' ' -f1)"

BRANCH="${BRANCH:-feature/orchestration-plane}"
TARGET="${1:-}"
REPO_DIR="/opt/plane"
ENV_DIR="/opt/plane/env"
QUADLET_SRC="$REPO_DIR/scripts/quadlet"
QUADLET_DST="${XDG_CONFIG_HOME:-$HOME/.config}/containers/systemd"
DAG_DIR="/opt/plane/airflow-dags"

ok()   { echo "  ✔ $1"; }
# su/login 进入的 shell 可能缺用户总线变量（systemctl --user 依赖）——
# linger 已启用时 /run/user/<uid>/bus 存在，只是 env 没指过去（11-28 实证）
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=$XDG_RUNTIME_DIR/bus}"
fail() { echo "  ✘ $1"; exit 1; }
step() { echo ""; echo "== [${1:-?}] ${2:-} =="; }

MAINTENANCE_ACTIVE=0
SCHEMA_MIGRATED=0
TARGET_UNITS_READY=0
resume_after_failed_deploy() {
  status=$?
  if [ "$status" -eq 0 ]; then
    trap - EXIT
    return
  fi
  recovery_failed=0
  if [ "$MAINTENANCE_ACTIVE" = "1" ]; then
    [ ! -f "${STAGE_FILE:-/nonexistent}" ] || cat "$STAGE_FILE"
    echo "  上一部署版本: ${PREVIOUS_DEPLOYED:-unknown}；目标版本: ${COMMIT:-unknown}"
    if [ "$SCHEMA_MIGRATED" = "1" ] && [ "$TARGET_UNITS_READY" = "0" ]; then
      echo "  ✘ 数据库已迁移但目标单元尚未就位：禁止启动旧代码，服务保持暂停，需用目标版本继续部署或按备份回滚"
      status=90
    else
      echo "  ↻ 恢复当前目标/旧单元，并逐项检查启动结果"
      for unit in airflow-scheduler plane-worker plane-celery-worker plane-api; do
        if ! systemctl --user start "$unit"; then
          echo "  ✘ 恢复失败: $unit"
          recovery_failed=1
        fi
      done
      [ "$recovery_failed" = "0" ] || status=90
    fi
  fi
  trap - EXIT
  printf 'stage=%s commit=%s previous=%s recovery_failed=%s\n' \
    "$(cat "${STAGE_FILE:-/dev/null}" 2>/dev/null)" "${COMMIT:-unknown}" \
    "${PREVIOUS_DEPLOYED:-unknown}" "$recovery_failed" > "${STAGE_FILE:-/tmp/plane-deploy-failure}.failure"
  logger -t plane-deploy -- "deployment failed status=$status commit=${COMMIT:-unknown} previous=${PREVIOUS_DEPLOYED:-unknown} recovery_failed=$recovery_failed" 2>/dev/null || true
  exit "$status"
}
trap resume_after_failed_deploy EXIT

cd "$REPO_DIR"
exec 9>"$REPO_DIR/.deploy.lock"
flock -n 9 || fail "已有部署正在进行（.deploy.lock）"
PREVIOUS_DEPLOYED="$(cat "$REPO_DIR/DEPLOYED" 2>/dev/null || git rev-parse --short HEAD)"
# DEPLOYED 只表示当前版本，重复部署同一 commit 时不能把它误记成自己的上一版。
# 独立记录真正的上一成功版本；只有成功切换到不同 commit 时才更新。
PREVIOUS_SUCCESSFUL="$(cat "$REPO_DIR/DEPLOYED.previous" 2>/dev/null || true)"
STAGE_FILE="$REPO_DIR/.deploy-stage"
mark_stage() { printf '%s commit=%s previous=%s\n' "$1" "${COMMIT:-pending}" "$PREVIOUS_DEPLOYED" > "$STAGE_FILE"; }

# ── [1] 代码：拉取 + 钉版本 ─────────────────────────────────────────
step 1 "代码同步"
git fetch --all --prune 2>&1 | tail -1 || fail "git fetch 失败（网络）"
git checkout -q "${TARGET:-origin/$BRANCH}" || fail "checkout ${TARGET:-$BRANCH} 失败"
COMMIT="$(git rev-parse --short HEAD)"
if [ "${REEXEC:-}" != "done" ] && [ "$(sha256sum "$REPO_DIR/scripts/deploy-aliyun.sh" | cut -d' ' -f1)" != "$SELF_HASH_START" ]; then
  echo "  ↻ 脚本已更新（本仓库部署自身），释放锁后换新版重跑"
  flock -u 9
  exec 9>&-
  REEXEC=done exec bash "$REPO_DIR/scripts/deploy-aliyun.sh" "$@"
fi
ok "部署版本 $COMMIT（探活成功后写 DEPLOYED）"

# ── [2] 前置初始化与校验（fail-closed：缺什么立刻停，不带病部署）────
step 2 "前置初始化与校验"
# env 文件：缺失则从模板落地（已存在不动——外置资产不随部署覆盖）
for _e in api:aliyun-api.env.example airflow:airflow.env.example; do
  _name="${_e%%:*}"; _tpl="${_e##*:}"
  if [ ! -f "$ENV_DIR/$_name.env" ]; then
    mkdir -p "$ENV_DIR"
    cp "$REPO_DIR/scripts/env/$_tpl" "$ENV_DIR/$_name.env"
    ok "env 已从模板落地（$ENV_DIR/$_name.env）"
  fi
done
# airflow SimpleAuthManager 用户文件：从 secret 生成（含密码，600 不进 git/镜像）
AFU="$(podman run --rm --secret plane-airflow-user,type=mount docker.io/library/alpine cat /run/secrets/plane-airflow-user)"
AFP="$(podman run --rm --secret plane-airflow-pass,type=mount docker.io/library/alpine cat /run/secrets/plane-airflow-pass)"
[ -n "$AFU" ] && [ -n "$AFP" ] || fail "airflow 管理凭据 secret 读取为空"
printf '%s:%s:Admin
' "$AFU" "$AFP" > /opt/plane/airflow-users.cfg
chmod 600 /opt/plane/airflow-users.cfg
unset AFU AFP
ok "airflow users.cfg 已生成（600）"
# env 键漂移检查：模板新增键未同步进实例文件时显式告警（不自动加值——
# 敏感键需人工确认）。12-01/12-02 两次实证：AWS_S3_BUCKET_NAME、JWT_SECRET
# 都因"实例文件已存在就不再覆盖"而静默不同步
for _pair in api:aliyun-api airflow:airflow; do
  _n="${_pair%%:*}"; _t="${_pair##*:}"
  [ -f "$ENV_DIR/$_n.env" ] || continue
  _missing=$(comm -23 \
    <(grep -oE '^[A-Z_][A-Z0-9_]*=' "$REPO_DIR/scripts/env/$_t.env.example" | sort -u) \
    <(grep -oE '^[A-Z_][A-Z0-9_]*=' "$ENV_DIR/$_n.env" | sort -u) | tr -d '=')
  [ -z "$_missing" ] || echo "  ⚠ $_n.env 缺少模板键（需人工确认补值）：$(echo $_missing)"
done
# minio Plane 侧资源：幂等引导（桶/账号/策略——已建自动跳过）
bash "$REPO_DIR/scripts/bootstrap-minio-plane.sh" || fail "minio 资源初始化失败"
# secret：缺哪些列出来（交互类不自动补——人工凭据必须人输，见 bootstrap 脚本）
_MISSING_S=""
for s in plane-pg-pass plane-minio-secret plane-secret-key plane-live-secret \
         plane-internal-token plane-tenant-token plane-airflow-db-pass \
         plane-airflow-user plane-airflow-pass; do
  podman secret inspect "$s" >/dev/null 2>&1 || _MISSING_S="$_MISSING_S $s"
done
[ -z "$_MISSING_S" ] || fail "缺 secret：$_MISSING_S（跑 scripts/bootstrap-plane-secrets.sh 交互输入，已建自动跳过）"
ok "env + minio 资源 + 9 枚 secret 齐备"

# ── [3] 构建五镜像（tag=commit，版本可追溯）─────────────────────────
step 3 "构建镜像（tag=$COMMIT）"
build() { # $1=tag名 $2=dockerfile路径
  echo "  build $1 ..."
  podman build --format docker -t "localhost/$1:$COMMIT" -f "$2" "$REPO_DIR" \
    --build-arg PUBLIC_BASE_URL="${PUBLIC_BASE_URL:-http://8.130.36.59:19100}" \
    || fail "镜像 $1 构建失败"
}
build plane-api        apps/api/Dockerfile
build plane-web        apps/web/Dockerfile
build plane-url-mcp    services/url-mcp/Dockerfile
build plane-doc-mcp    services/doc-mcp/Dockerfile
build plane-platform-tools services/platform-tools-mcp/Dockerfile
# 官方镜像直用（airflow 三容器/redis），只确保在场
podman pull --quiet docker.io/apache/airflow:3.3.2-python3.11 >/dev/null 2>&1 || true
podman pull --quiet docker.io/library/redis:7-alpine >/dev/null 2>&1 || true
ok "五自建镜像 + 两官方镜像就绪"

# ── [3.5] 数据安全：维护窗口 + 快照 + 数据/结构迁移 ──────────────────
step "3.5" "维护窗口与数据迁移"
# 不要求业务单据结束：暂停新写入/调度，迁移后由队列、sensor 与 stalled 恢复续跑。
# 先停 API 防新请求，随后停调度与 worker；失败 EXIT trap 会恢复当前单元。
MAINTENANCE_ACTIVE=1
mark_stage "maintenance_pausing"
systemctl --user stop plane-api airflow-scheduler plane-worker plane-celery-worker \
  || fail "维护窗口暂停失败"
ok "API / worker / scheduler 已暂停，活动执行等待迁移后续跑"
BACKUP_DIR="/opt/plane/backups"
mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y%m%d-%H%M%S)-$COMMIT"
# custom dump：非空 + pg_restore 目录可读 + SHA256，避免“有文件但不可恢复”。
BACKUP_FILE="$BACKUP_DIR/plane-$STAMP.dump"
mark_stage "backup_started"
podman exec pg pg_dump -U plane -Fc plane > "$BACKUP_FILE" || fail "pg_dump 失败——不带备份不做迁移"
[ -s "$BACKUP_FILE" ] || fail "数据库备份为空"
podman exec -i pg pg_restore --list < "$BACKUP_FILE" >/dev/null || fail "数据库备份目录不可读"
sha256sum "$BACKUP_FILE" > "$BACKUP_FILE.sha256"
ls -t "$BACKUP_DIR"/plane-*.dump 2>/dev/null | tail -n +11 | xargs -r rm -f
ok "plane 库已快照并校验（$(basename "$BACKUP_FILE")，保留最近 10 份）"
# Django 结构迁移（幂等：无变更 no-op；失败即止）
podman run --rm --network agw-net \
  --env-file "$ENV_DIR/api.env" \
  --secret plane-pg-pass,type=env,target=POSTGRES_PASSWORD \
  --secret plane-secret-key,type=env,target=SECRET_KEY \
  --secret plane-internal-token,type=env,target=ORCHESTRATION_INTERNAL_TOKEN \
  "localhost/plane-api:$COMMIT" python manage.py migrate \
  || fail "Django migrate 失败（可从 $BACKUP_DIR 快照回滚）"
podman run --rm --network agw-net \
  --env-file "$ENV_DIR/api.env" \
  --secret plane-pg-pass,type=env,target=POSTGRES_PASSWORD \
  --secret plane-secret-key,type=env,target=SECRET_KEY \
  "localhost/plane-api:$COMMIT" python manage.py migrate --check \
  || fail "迁移后仍有未应用 migration"
SCHEMA_MIGRATED=1
mark_stage "schema_migrated"
ok "Django migrate 完成并确认无未应用 migration"
# 平台分派器按工作区绑定解析租户与应用凭据；同租户多工作区只发布/部署一次。
# 人员只负责首次创建定义，应用账号在授权范围内发布当前 draft 并确保 active/stable。
# 必须在 worker 恢复消费前完成，避免活动执行迁移后调用尚未就位的 release。
podman run --rm --network agw-net \
  --env-file "$ENV_DIR/api.env" \
  --secret plane-pg-pass,type=env,target=POSTGRES_PASSWORD \
  --secret plane-secret-key,type=env,target=SECRET_KEY \
  --secret plane-internal-token,type=env,target=ORCHESTRATION_INTERNAL_TOKEN \
  "localhost/plane-api:$COMMIT" python manage.py provision_workflow_router --all-bound \
  || fail "workflow-router 发布/部署未就绪"
ok "已绑定租户的 workflow-router 均已发布并处于 active/stable"
# 实例注册（幂等）：首个 Instance 行由此创建——官方镜像启动流程自带此步，
# 自建镜像缺它则 god-mode 白屏（is_activated:false 水合崩，11-28 实证）。
# 末尾 metrics 投递在无 celery 时可能报错，行已建即算成功，以 API 复核为准。
podman run --rm --network agw-net \
  --env-file "$ENV_DIR/api.env" \
  --secret plane-pg-pass,type=env,target=POSTGRES_PASSWORD \
  --secret plane-secret-key,type=env,target=SECRET_KEY \
  "localhost/plane-api:$COMMIT" python manage.py register_instance "deploy-$(hostname)-$COMMIT" \
  | tail -1 || true
# 清 /api/instances/ 的 2h API 缓存（注册前状态会被钉住，god-mode/校验同吃假数据——
# 11-29 实证"已注册但 API 报 false"即此缓存作祟）
for _k in $(podman exec plane-redis redis-cli --scan --pattern '*api/instances*'); do
  podman exec plane-redis redis-cli DEL "$_k" >/dev/null
done
# 校验判据=响应含 config 对象（3.3.2 实证：注册成功响应为 {"config":{...}}，
# 无 is_activated 字段——未注册才是 {"is_activated":false} 简化形；此前 grep
# 不存在的字段致校验恒假）
# 实例响应检查延后到新 API 启动后；维护窗口内旧 API 处于暂停状态。
ok "实例注册命令完成（新 API 启动后复核响应）"
# Airflow 前置：pg 建 airflow 库+账号（幂等；密码=secret plane-airflow-db-pass）
# 读 secret 的可靠姿势：借一次性容器 cat 文件（inspect --format SecretData
# 在部分 podman 版本返回空——2026-11-28 实证建出过空密码账号）
AFPASS="$(podman run --rm --secret plane-airflow-db-pass,type=mount docker.io/library/alpine cat /run/secrets/plane-airflow-db-pass)"
[ -n "$AFPASS" ] || fail "plane-airflow-db-pass 读取为空"
podman exec pg psql -U postgres -c "DO \$\$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='airflow') THEN CREATE ROLE airflow LOGIN PASSWORD '${AFPASS}'; ELSE ALTER ROLE airflow PASSWORD '${AFPASS}'; END IF; END \$\$;" \
  || fail "airflow 账号创建失败"
podman exec pg psql -U postgres -tc "SELECT 1 FROM pg_database WHERE datname='airflow'" | grep -q 1 \
  || podman exec pg psql -U postgres -c "CREATE DATABASE airflow OWNER airflow;" \
  || fail "airflow 库创建失败"
unset AFPASS
ok "airflow 库+账号就绪"
# Airflow 元数据迁移（首次初始化 + 升级同一条命令）
podman run --rm --network agw-net \
  -e AIRFLOW__DATABASE__SQL_ALCHEMY_CONN_CMD="python -c \"import sys;sys.stdout.write('postgresql+psycopg://airflow:'+open('/run/secrets/plane-airflow-db-pass').read().strip()+'@pg:5432/airflow')\"" \
  --secret plane-airflow-db-pass \
  --entrypoint airflow docker.io/apache/airflow:3.3.2-python3.11 db migrate \
  || fail "airflow db migrate 失败"
ok "airflow db migrate 完成"

# ── [4] quadlet 就位 + 按依赖顺序启动 ───────────────────────────────
step 4 "容器就位与启动"
mkdir -p "$QUADLET_DST" "$DAG_DIR"
# 镜像 tag 替换：quadlet 模板写 v1 占位，部署时替换为本次 commit
for f in "$QUADLET_SRC"/*.container; do
  name="$(basename "$f")"
  sed "s/:v1$/:$COMMIT/" "$f" > "$QUADLET_DST/$name"
done
# 目录镜像：仓库已删除的 quadlet 在服务器同步停用+清理（防残留单元复活——
# 11-28 airflow-worker 实证：仓库删了服务器还在，崩溃循环单元永生）
for _dst in "$QUADLET_DST"/*.container; do
  [ -e "$_dst" ] || continue
  _name="$(basename "$_dst")"
  [ -f "$QUADLET_SRC/$_name" ] || {
    systemctl --user disable --now "${_name%.container}.service" >/dev/null 2>&1 || true
    rm -f "$_dst"
    ok "已清理仓库移除的单元：$_name"
  }
done
ok "quadlet ×$(ls "$QUADLET_SRC" | wc -l | tr -d ' ') 已就位（镜像 tag=$COMMIT）"
systemctl --user daemon-reload

start_unit() {  # $1=单元名
  systemctl --user enable --now "$1" >/dev/null 2>&1 || true
  systemctl --user restart "$1" || fail "$1 启动失败（journalctl --user -u $1 -n 30）"
}
# 顺序：redis → api(migrate 内含首启) → worker → web → airflow → MCP
# LocalExecutor 下 scheduler 内部自孵化任务子进程（测试服 ps 实证），无独立 worker
for u in redis plane-api plane-worker plane-celery-worker plane-web \
         airflow-api airflow-scheduler airflow-dag-processor \
         url-mcp doc-mcp platform-tools-mcp; do
  start_unit "$u"; echo "  ✔ $u 已启动"
done
TARGET_UNITS_READY=1
mark_stage "containers_started"

# ── [5] 逐项探活（fail-fast）────────────────────────────────────────
step 5 "探活"
probe() { # $1=描述 $2=命令
  # 默认 60×2s=120s：celery worker 冷启动 import 大量任务+连 broker 常超 60s
  #（12-01 实证误判），放宽到 120s；快就绪的仍秒过
  for _ in $(seq 1 60); do eval "$2" >/dev/null 2>&1 && { ok "$1"; return 0; }; sleep 2; done
  fail "$1 探活失败"
}
probe "redis PONG"       "podman exec plane-redis redis-cli ping | grep -q PONG"
probe "plane api 18101"  "curl -sf -o /dev/null http://127.0.0.1:18101/api/instances/"
curl -s "http://127.0.0.1:18101/api/instances/?bust=1" | grep -q '"config"' \
  || fail "实例未注册成功（响应无 config 对象）"
ok "实例已注册（新 API 响应含 config）"
# celery 两段式（verify 脚本同款定案）：进程在=部署成功；ping 是注册确认，
# 冷启动常超窗口——降级警告不中止部署（12-02 体检误报同源，勿再单点 ping 卡部署）
if podman exec plane-celery-worker sh -c 'for d in /proc/[0-9]*/cmdline; do tr "\0" " " < "$d" 2>/dev/null | grep -q "celery.*worker" && exit 0; done; exit 1' 2>/dev/null; then
  if podman exec plane-celery-worker celery -A plane inspect ping 2>/dev/null | grep -q pong; then
    ok "celery worker（ping 已注册）"
  else
    echo "  ⚠ celery worker 进程在，ping 注册中（冷启动，消费不受影响）"
  fi
else
  fail "celery worker 进程不存在"
fi
probe "plane-web 19100"  "curl -sf -o /dev/null http://127.0.0.1:19100/"
probe "airflow 18090"    "curl -sf -o /dev/null http://127.0.0.1:18090/api/v2/monitor/health"
probe "url-mcp 8624"     "curl -sf http://127.0.0.1:8624/health | grep -q url_reader"
probe "doc-mcp 8625"     "curl -sf http://127.0.0.1:8625/health | grep -q read_url"
podman exec plane-api python manage.py republish_orchestration_dags \
  || fail "published DAG 重发布失败"
IMPORT_ERRORS="pending"
for _ in $(seq 1 60); do
  if ! RAW_ERRORS="$(podman exec airflow-api airflow dags list-import-errors --output json 2>/dev/null)"; then
    fail "Airflow list-import-errors 命令失败"
  fi
  IMPORT_ERRORS="$(printf '%s' "$RAW_ERRORS" | tr -d '[:space:]')"
  [ "$IMPORT_ERRORS" = "[]" ] && break
  sleep 2
done
[ "$IMPORT_ERRORS" = "[]" ] || { echo "$RAW_ERRORS"; fail "Airflow DAG import errors 未清空"; }
[ "$(podman ps --format '{{.Names}}' | grep -xc 'plane-worker')" = "1" ] || fail "plane-worker 不是单实例"
mark_stage "dag_republished"
ok "探活全过，published DAG 已重发布且 Airflow 无 import errors"

# ── [6] 汇总 ────────────────────────────────────────────────────────
step 6 "部署完成"
ROLLBACK_TAG="$PREVIOUS_SUCCESSFUL"
if [ "$PREVIOUS_DEPLOYED" != "$COMMIT" ]; then
  ROLLBACK_TAG="$PREVIOUS_DEPLOYED"
  [ -z "$ROLLBACK_TAG" ] || printf '%s\n' "$ROLLBACK_TAG" > "$REPO_DIR/DEPLOYED.previous"
fi
printf '%s\n' "$COMMIT" > "$REPO_DIR/DEPLOYED"
mark_stage "completed"
MAINTENANCE_ACTIVE=0
echo "  版本: $COMMIT    容器: $(podman ps --format '{{.Names}}' | grep -cE 'plane|airflow|redis|url-mcp|doc-mcp|platform-tools')"
echo "  下一步（runbook §七 8-14）: 平台链注册 → 发布流程验证 → 端到端验收"
# 镜像卫生：当前 + 独立记录的上一成功版本。重复部署且历史缺失时无法确定
# 哪个旧 tag 真正成功过，此时保留全部版本，绝不靠猜测清理回滚资产。
if [ -n "$ROLLBACK_TAG" ] && [ "$ROLLBACK_TAG" != "$COMMIT" ]; then
  podman images --format "{{.Repository}}:{{.Tag}}" | grep -E "^localhost/plane-" | grep -v ":$COMMIT$" \
    | grep -v ":$ROLLBACK_TAG$" | xargs -r podman rmi >/dev/null 2>&1 || true
  ok "旧镜像已清（保留当前 $COMMIT 与上一成功版本 $ROLLBACK_TAG）"
else
  echo "  ⚠ 无独立的上一成功版本记录：保留全部现存版本镜像，不自动清理"
fi
podman image prune -f >/dev/null 2>&1 || true
