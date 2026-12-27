#!/bin/bash
# 通用 Stdio MCP 工具包「更新部署」：重打 bundle → 上传新版本 → PUT 更新工具定义 → 重发版物化
#
# 用法：
#   <构建 env> bash scripts/redeploy-tool-package.sh <包名> <build脚本相对路径> <工具名,工具名,...>
#
# 例（platform-tools，podman 生产）：
#   PLANE_INTERNAL_BASE=http://plane-api:18101 bash scripts/redeploy-tool-package.sh \
#     platform-tools services/platform-tools-mcp/build-bundle.sh \
#     request_human_input,read_attachment,read_supplements,upload_file
#
# 例（doc-parser）：
#   bash scripts/redeploy-tool-package.sh \
#     doc-parser services/doc-mcp/build-bundle.sh read_url
#
# 可覆盖 env：AGWMNGR / TENANT / MGR_USER / MGR_PASS
#   SKIP_AGENTS=yes —— 只更新工具定义、不重发版/不部署员工（多包连续发布
#   时用：全部包改完，最后由 bind-platform-tools.sh 统一一次部署，避免
#   每个包各触发一轮员工重部署）
# 构建 env（PLANE_INTERNAL_BASE / ORCHESTRATION_INTERNAL_TOKEN 等）直接透传给 build 脚本。
#
# 关键（12-10 真机验证）：
#   - 工具更新要用 PUT（POST 是「新建」，已存在会失败、不会指到新 offering）；
#   - 工具 offering 变了之后，引用它的 Agent draft 会「过期」，发布撞 conflict
#     「tool offering changed after the draft was saved」——所以发布前要先 PUT 重存 draft
#     （重存会重新解析工具到新 offering），再发布、再升级部署。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$DIR/.." && pwd)"

PKG_NAME="${1:?用法: <包名> <build脚本相对路径> <工具名,...>}"
BUILD_SCRIPT="${2:?用法: <包名> <build脚本相对路径> <工具名,...>}"
TOOL_NAMES="${3:?用法: <包名> <build脚本相对路径> <工具名,...>}"

AGWMNGR="${AGWMNGR:-http://127.0.0.1:19000}"
TENANT="${TENANT:-orch-v2}"

# ── ① 重打 bundle ──────────────────────────────────────────────────────────
echo "════════ ① 重打 ${PKG_NAME} bundle ════════"
bash "$REPO/$BUILD_SCRIPT"

# 找 build 脚本产出的 zip（在其所在目录的 dist/ 下）
PKG_DIR="$(dirname "$REPO/$BUILD_SCRIPT")"
BUNDLE_ZIP="$(ls "$PKG_DIR"/dist/*.zip 2>/dev/null | head -1)"
if [ -z "$BUNDLE_ZIP" ]; then
  echo "✘ 找不到构建产物 zip（$PKG_DIR/dist/*.zip）"; exit 1
fi
echo "  bundle: $BUNDLE_ZIP"

# ── ② 登录 + 上传 + 更新 + 重发版（Python 处理 JSON）─────────────────────
echo ""
echo "════════ ② 上传 + 更新工具 + 重发版 ════════"
if [ -n "${MGR_USER:-}" ] && [ -n "${MGR_PASS:-}" ]; then
  :  # 已注入
else
  read -r -p "agwmngr 平台管理员用户名: " MGR_USER
  read -r -s -p "密码: " MGR_PASS && echo
fi

export AGWMNGR TENANT PKG_NAME TOOL_NAMES BUNDLE_ZIP MGR_USER MGR_PASS REPO

python3 - <<'PY'
import json, os, sys, urllib.request, urllib.error, urllib.parse
sys.path.insert(0, os.path.join(os.environ["REPO"], "scripts", "lib"))
from deployment_wait import wait_for_applied_deployment

AGWMNGR = os.environ["AGWMNGR"].rstrip("/")
TENANT = os.environ["TENANT"]
PKG_NAME = os.environ["PKG_NAME"]
TOOL_NAMES = [t.strip() for t in os.environ["TOOL_NAMES"].split(",") if t.strip()]
BUNDLE_ZIP = os.environ["BUNDLE_ZIP"]
MGR_USER = os.environ["MGR_USER"]
MGR_PASS = os.environ["MGR_PASS"]

def call(method, path, token=None, body=None, ctype="application/json", timeout=90):
    url = AGWMNGR + path
    data = None
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if body is not None:
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        else:
            data = body if isinstance(body, bytes) else str(body).encode()
            headers["Content-Type"] = ctype
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()

def fail(msg, status=None, body=b""):
    detail = body.decode(errors="replace")[:300]
    print(f"✘ {msg}" + (f"（HTTP {status}: {detail}）" if status else ""))
    sys.exit(1)

# 登录
status, b = call("POST", "/api/admin/auth/login", body={"username": MGR_USER, "password": MGR_PASS})
if status != 200:
    fail("登录失败", status, b)
token = json.loads(b)["token"]
print("  ✅ 登录成功")

# 上传 bundle → 新 offering 版本
with open(BUNDLE_ZIP, "rb") as f:
    bundle_bytes = f.read()
desc = urllib.parse.quote(f"{PKG_NAME} tool package")
status, b = call("POST",
                 f"/api/platform/v1/tenants/{TENANT}/tools/packages?name={PKG_NAME}&description={desc}",
                 token, bundle_bytes, "application/zip")
if status // 100 != 2:
    fail("上传失败", status, b)
offering = json.loads(b)
offering_id = offering["offeringId"]
print(f"  ✅ 已上传 {PKG_NAME} → offering {offering_id}（version {offering.get('version')}）")

# 更新/创建工具定义（PUT 优先，POST 兜底；支持改名映射）
# RENAMES="旧名:新名,..." —— 工具改名时**原地 PUT 旧定义**（改名字段+指向新
# offering），定义 id 不变、draft 引用保持有效。12-11 实证：无改名支持时
# 走 POST 新建，旧定义残留 → 员工 draft 引用悬空 + 新旧工具并存。
status, b = call("GET", f"/api/platform/v1/tenants/{TENANT}/tools", token)
if status // 100 != 2:
    fail("读工具列表失败", status, b)
tool_by_name = {t["name"]: t for t in json.loads(b).get("items", [])}

# 映射方向：新名 → 旧名（按新名在清单里找不到定义时，反查它改名前的旧定义）
renames = {}
for pair in os.environ.get("RENAMES", "").split(","):
    if pair.strip():
        old, new = pair.split(":", 1)
        renames[new.strip()] = old.strip()

tool_ids = set()
for name in TOOL_NAMES:
    existing = tool_by_name.get(name)
    if not existing:
        old = renames.get(name)
        if old and tool_by_name.get(old):
            existing = tool_by_name[old]
            print(f"  ↳ 改名：{old} → {name}（原地 PUT，定义 id 不变）")
    if existing:
        body = {"name": name, "description": existing.get("description", ""),
                "offering_id": offering_id, "tool_name": name}
        status, b = call("PUT", f"/api/platform/v1/tenants/{TENANT}/tools/{existing['id']}", token, body)
        if status // 100 != 2:
            fail(f"更新工具 {name} 失败", status, b)
        tool_ids.add(existing["id"])
        print(f"  ✅ 更新工具 {name}（{existing['id']}）→ offering {offering_id}")
    else:
        body = {"name": name, "description": "", "offering_id": offering_id, "tool_name": name}
        status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/tools", token, body)
        if status // 100 != 2:
            fail(f"创建工具 {name} 失败", status, b)
        tool_ids.add(json.loads(b)["id"])
        print(f"  ✅ 创建工具 {name}")

# 重发版 + 升级部署（物化新 offering）
if os.environ.get("SKIP_AGENTS", "").lower() == "yes":
    print("── SKIP_AGENTS=yes：工具定义已更新，跳过员工重发版/部署（稍后由绑定脚本统一部署）")
    sys.exit(0)
status, b = call("GET", f"/api/platform/v1/tenants/{TENANT}/agents", token)
if status // 100 != 2:
    fail("读员工列表失败", status, b)
agents = json.loads(b).get("items", [])

published = none = failed = 0
for a in agents:
    aid = a["id"]
    status, b = call("GET", f"/api/platform/v1/tenants/{TENANT}/agents/{aid}", token)
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（读详情）"); continue
    detail = json.loads(b)
    bound = set(detail.get("draft", {}).get("resources", {}).get("toolDefinitionIds", []))
    if not (bound & tool_ids):
        none += 1; continue

    # ① 重存 draft（重新解析工具到新 offering，清掉「draft 过期」状态）
    ver = detail["version"]
    status, b = call("PUT", f"/api/platform/v1/tenants/{TENANT}/agents/{aid}", token,
                     {"expected_version": ver, "draft": detail["draft"]})
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（重存 draft）"); continue
    ver2 = json.loads(b)["version"]

    # ② 发布
    status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/agents/{aid}/releases", token,
                     {"expected_version": ver2})
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（发布）: {b.decode(errors='replace')[:150]}"); continue
    rel = json.loads(b).get("number")

    # ③ 部署新实例（in-place upgrade 已退役，改 create → key-binding → apply(offline) → online）
    import random as _rnd
    rk = f"redeploy-{PKG_NAME}-{aid}-{_rnd.randint(0, 999999)}"
    status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/deployments", token,
                     {"definition_id": aid, "release_number": rel, "gateway_id": "default", "request_key": rk})
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（新建实例）: {b.decode(errors='replace')[:150]}"); continue
    new_dep = json.loads(b)["id"]
    status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}/key-binding", token, "{}")
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（绑密钥）: {b.decode(errors='replace')[:150]}"); continue
    apply_timed_out = False
    try:
        status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}/apply", token,
                         {"start_offline": True, "request_key": f"redeploy-apply-{_rnd.randint(0, 999999)}"},
                         timeout=600)
    except TimeoutError:
        apply_timed_out = True
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, TimeoutError):
            raise
        apply_timed_out = True
    if not apply_timed_out and status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（离线部署）: {b.decode(errors='replace')[:150]}"); continue
    if apply_timed_out:
        print(f"  ↳ {aid} apply 客户端超时，改读现有实例状态，不重复 apply")
    def deployment_state():
        state_status, state_body = call(
            "GET", f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}", token)
        if state_status != 200:
            raise RuntimeError(f"read deployment HTTP {state_status}: {state_body.decode(errors='replace')[:200]}")
        return json.loads(state_body)
    try:
        wait_for_applied_deployment(release=rel, fetch=deployment_state)
    except (RuntimeError, TimeoutError) as exc:
        failed += 1; print(f"  [FAIL] {aid}（等待 applied，实例 {new_dep}）: {exc}"); continue
    status, b = call("POST", f"/api/platform/v1/tenants/{TENANT}/deployments/{new_dep}/online", token,
                     {"request_key": f"redeploy-online-{_rnd.randint(0, 999999)}"})
    if status // 100 != 2:
        failed += 1; print(f"  [FAIL] {aid}（上线）: {b.decode(errors='replace')[:150]}"); continue
    print(f"  ✅ {aid} → release {rel} → 新实例 {new_dep} 已部署上线")
    published += 1

print(f"── 完成：重发版 {published} / 未引用 {none} / 失败 {failed}")
sys.exit(1 if failed else 0)
PY
