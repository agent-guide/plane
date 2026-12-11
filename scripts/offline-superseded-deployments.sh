#!/bin/bash
# 下线被新版本取代的旧部署实例（终态收口，attachment v2 §五 Phase C）。
#
# 原则：同一 (tenant, definition) 只保留最新的 active 实例，其余 active 全部
# take-offline（释放网关进程——agw 容器 pids-limit=2048，12-11 实证 1986/2048
# 打满导致 fork/exec EAGAIN、turn 502）。partial_failure/deleting 等非 active
# 状态不在本脚本范围（partial_failure 手工排查，deleted 已释放）。
#
# 用法（默认 dry-run 只列清单；确认无误后 APPLY=yes 真正执行）：
#   AGWMNGR=http://127.0.0.1:19000 MGR_USER=platformadmin1 \
#     bash scripts/offline-superseded-deployments.sh [tenant1,tenant2]
#   APPLY=yes AGWMNGR=... MGR_USER=... bash scripts/offline-superseded-deployments.sh [tenant1,tenant2]
set -euo pipefail
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
TENANTS="${1:-orch-v2,hong-dou-shan}"
APPLY="${APPLY:-no}"

if [ -z "${MGR_USER:-}" ] || [ -z "${MGR_PASS:-}" ]; then
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
export AGWMNGR TENANTS APPLY MGR_USER MGR_PASS

python3 - <<'PY'
import json, os, sys, urllib.request, urllib.error

AGWMNGR = os.environ["AGWMNGR"].rstrip("/")
TENANTS = [t.strip() for t in os.environ["TENANTS"].split(",") if t.strip()]
APPLY = os.environ.get("APPLY", "no").lower() == "yes"

def call(method, path, token=None, body=None):
    url = AGWMNGR + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, method=method, data=data, headers={
        **({"Authorization": "Bearer " + token} if token else {}),
        **({"Content-Type": "application/json"} if body is not None else {}),
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

status, b = call("POST", "/api/admin/auth/login",
                 body={"username": os.environ["MGR_USER"], "password": os.environ["MGR_PASS"]})
if status != 200:
    print(f"✘ 登录失败（HTTP {status}）"); sys.exit(1)
token = json.loads(b)["token"]
print("✅ 登录成功")

stale_total = 0
for tenant in TENANTS:
    status, b = call("GET", f"/api/platform/v1/tenants/{tenant}/deployments", token)
    if status // 100 != 2:
        print(f"✘ {tenant}: 读部署列表失败（HTTP {status}）"); continue
    items = json.loads(b).get("items", [])
    latest: dict[str, dict] = {}
    for d in items:
        key = d["definitionId"]
        cur = latest.get(key)
        if (cur is None
                or d.get("requestedReleaseNumber", 0) > cur.get("requestedReleaseNumber", 0)
                or (d.get("requestedReleaseNumber") == cur.get("requestedReleaseNumber")
                    and str(d.get("updatedAt", "")) > str(cur.get("updatedAt", "")))):
            latest[key] = d
    stale = [d for d in items
             if d.get("lifecycleState") == "active"
             and latest.get(d["definitionId"], {}).get("id") != d["id"]]
    print(f"── {tenant}: 部署 {len(items)}，最新保留 {len(latest)}，待下线 {len(stale)}")
    for d in stale:
        print(f"  待下线 {d['id']}  {d['definitionId']}  release {d.get('requestedReleaseNumber')}")
    if not APPLY:
        continue
    for d in stale:
        rk = f"offline-superseded-{d['id'].rsplit(':', 1)[-1]}"
        status, b = call("POST",
                         f"/api/platform/v1/tenants/{tenant}/deployments/{d['id']}/take-offline",
                         token, {"request_key": rk})
        ok = status // 100 == 2
        print(f"  {'✅ 已下线' if ok else '✘ 下线失败'} {d['id']}（HTTP {status}）"
              + ("" if ok else ": " + b.decode(errors="replace")[:150]))
        stale_total += 1 if ok else 0

if not APPLY:
    print("── dry-run 结束（未做任何变更）。确认清单无误后加 APPLY=yes 执行。")
else:
    print(f"── 完成：本轮下线 {stale_total} 个实例。网关进程释放为异步，可用 "
          "podman exec agw sh -c 'cat /sys/fs/cgroup/pids.current' 复核水位。")
PY
