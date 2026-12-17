#!/bin/bash
# 存量员工批量绑定 Stdio MCP 平台工具（幂等可重放）。
#
# 用法（多租户各跑一次，TENANT 必传）：
#   AGWMNGR=http://127.0.0.1:19000 TENANT=<租户slug> MGR_USER=platformadmin1 \
#     bash scripts/bind-platform-tools.sh
#
# 逻辑（全程 Python，2026-12-11 起——bash+curl 拼 JSON 层出事故，改用与
# redeploy-tool-package.sh 同款实现）：
#   遍历租户员工 → draft 摘除 platform-tools 整包引用（tool:package:）
#   + 补绑 5 个 Stdio 工具定义 → PUT 改稿 → 发布 release → 新实例部署。
#
# 2026-12-11 实证要点（排障五轮）：
#   - Gateway 跨 Connector 工具重名注册终止 → turn 502（1ms/0 调用）：
#     员工 draft 同时引用旧「platform-tools」整包与新单项工具；
#   - 整包引用形态是 tool:package:{offering}:{digest}，按定义名/id 摘除
#     均扑空，须按 tool:package: 前缀 + 该租户 platform-tools 历史
#     offering 号（PLATFORM_PACKAGE_OFFERINGS）判定；
#   - url_reader（gateway-backed HTTP API 旧形态）一并摘除，功能由
#     read_url（原 parse_document，stdio）覆盖。
set -euo pipefail
AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
TENANT="${TENANT:?用法: TENANT=<租户slug> ...}"
PLATFORM_PACKAGE_OFFERINGS="${PLATFORM_PACKAGE_OFFERINGS:-15,17,56}"

if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  :  # 已注入
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi
export AGWMNGR TENANT PLATFORM_PACKAGE_OFFERINGS MGR_USER MGR_PASS

python3 - <<'PY'
import json, os, sys, urllib.request, urllib.error

AGWMNGR = os.environ["AGWMNGR"].rstrip("/")
TENANT = os.environ["TENANT"]
BASE = AGWMNGR + "/api/platform/v1/tenants/" + TENANT
PKG_PREFIXES = tuple(f"tool:package:{n}:" for n in os.environ["PLATFORM_PACKAGE_OFFERINGS"].split(","))
TOOL_NAMES = ["request_human_input", "read_attachment", "read_supplements", "upload_file", "read_url"]

def call(method, path, body=None):
    req = urllib.request.Request(AGWMNGR + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={**({"Content-Type": "application/json"} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

status, b = call("POST", "/api/admin/auth/login",
                 body={"username": os.environ["MGR_USER"], "password": os.environ["MGR_PASS"]})
if status != 200:
    print(f"✘ 登录失败（HTTP {status}）"); sys.exit(1)
token = json.loads(b)["token"]
print("✅ 登录成功")

def call2(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token,
                 **({"Content-Type": "application/json"} if body is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

# 工具定义 id（按名单取，缺失的报 WARN 跳过——如 doc-parser 未发布）
status, b = call2("GET", "/tools")
if status // 100 != 2:
    print(f"✘ 读工具列表失败（HTTP {status}）"); sys.exit(1)
by_name = {t["name"]: t["id"] for t in json.loads(b).get("items", [])}
want_ids = []
for name in TOOL_NAMES:
    tid = by_name.get(name)
    if tid:
        want_ids.append(tid)
        print(f"  [OK] 工具 {name} → {tid}")
    else:
        print(f"  [WARN] 工具 {name} 不存在（先发布对应工具包）——跳过")
if not want_ids:
    print("✘ 无任何工具可绑定"); sys.exit(1)

# 遍历员工
status, b = call2("GET", "/agents")
if status // 100 != 2:
    print(f"✘ 读员工列表失败（HTTP {status}）"); sys.exit(1)
agents = json.loads(b).get("items", [])
print(f"── 员工 {len(agents)} 个")

bound = failed = skipped = 0
for a in agents:
    aid = a["id"]
    if aid.endswith(":workflow-router"):
        print(f"  [SKIP] {aid}（平台分派器禁止绑定工作工具）")
        skipped += 1
        continue
    try:
        status, b = call2("GET", f"/agents/{aid}")
        if status // 100 != 2:
            print(f"  [FAIL] {aid}（读详情 HTTP {status}）"); failed += 1; continue
        detail = json.loads(b)
        ver, draft = detail["version"], detail["draft"]
        tools = draft.setdefault("resources", {}).setdefault("toolDefinitionIds", [])
        strip_ids = [t for t in os.environ.get("STRIP_DEFINITION_IDS", "").split(",") if t]
        removed = [t for t in tools if t.startswith(PKG_PREFIXES) or t in strip_ids]
        tools = [t for t in tools if not t.startswith(PKG_PREFIXES) and t not in strip_ids]
        missing = [t for t in want_ids if t not in tools]
        # 不再 SKIP「草稿已终态」的员工：其部署实例可能仍挂在脏 release 上
        # （12-11 实证：release 4 冻结了重名配置，重部署同版本也带冲突）——
        # 一律重发版+新实例，保证脱离历史脏配置。代价是每次运行都出新版本。
        tools.extend(t for t in want_ids if t not in tools)
        draft["resources"]["toolDefinitionIds"] = tools
        if removed:
            print(f"  REMOVED:{','.join(removed)}")
        status, b = call2("PUT", f"/agents/{aid}",
                          {"expected_version": ver, "draft": draft})
        if status // 100 != 2:
            body = b.decode(errors="replace")
            # 归档/退役员工（not editable）不需要绑工具——正确跳过，不算失败
            #（2026-12-11 orch-v2 实证：6 个 archived 员工误报 FAIL）
            if "not editable" in body:
                print(f"  [SKIP] {aid}（已归档/退役，无需绑定）"); skipped += 1; continue
            print(f"  [FAIL] {aid}（改稿 HTTP {status}: {body[:200]}）"); failed += 1; continue
        status, b = call2("GET", f"/agents/{aid}")
        ver2 = json.loads(b)["version"]
        status, b = call2("POST", f"/agents/{aid}/releases", {"expected_version": ver2})
        if status // 100 != 2:
            print(f"  [FAIL] {aid}（发布 HTTP {status}: {b.decode(errors='replace')[:200]}）"); failed += 1; continue
        rel = json.loads(b).get("number")
        import random
        rk = f"bind-{aid.split(':')[-1]}-{random.randint(0, 999999)}"
        status, b = call2("POST", "/deployments", {"definition_id": aid, "release_number": rel,
                                           "gateway_id": "default", "request_key": rk})
        if status // 100 != 2:
            print(f"  [FAIL] {aid}（新建实例 HTTP {status}: {b.decode(errors='replace')[:200]}）"); failed += 1; continue
        newdep = json.loads(b)["id"]
        ok = False
        for step, body in (("key-binding", {}), ("apply", {"start_offline": True, "request_key": rk + "-apply"})):
            status, b = call2("POST", f"/deployments/{newdep}/{step}", body)
            if status // 100 != 2:
                print(f"  [FAIL] {aid}（{step} HTTP {status}: {b.decode(errors='replace')[:200]}）"); failed += 1; break
        else:
            # apply 异步物化：轮询等 applied_release 就绪再 online（12-11 实证：
            # 立即 online 撞「no applied release」409，晚于物化窗口则稳）
            import time
            for _ in range(24):  # 最多 120s
                status, b = call2("GET", f"/deployments/{newdep}")
                dep = json.loads(b)
                if (dep.get("appliedReleaseNumber") == rel
                        and dep.get("operationState") == "stable"):
                    ok = True; break
                time.sleep(5)
            if not ok:
                print(f"  [FAIL] {aid}（apply 物化 120s 未完成，deployment {newdep} 留待 retry）"); failed += 1
            else:
                status, b = call2("POST", f"/deployments/{newdep}/online", {"request_key": rk + "-online"})
                if status // 100 != 2:
                    print(f"  [FAIL] {aid}（online HTTP {status}: {b.decode(errors='replace')[:200]}）"); failed += 1
                else:
                    print(f"  [OK] {aid} → release {rel} → 新实例 {newdep} 已部署上线")
                    bound += 1
    except Exception as exc:
        print(f"  [FAIL] {aid}（异常: {exc}）"); failed += 1

print(f"── 完成：绑定 {bound} / 失败 {failed}")
sys.exit(1 if failed else 0)
PY
