# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""网关直调（Phase 1）——权威设计 docs/v2/gateway-direct-call-design-v2.md。

链路（全部 12-04 代码核验）：
  应用平台令牌（workspace 绑定，platform_connections）
    → GET  consumer/deployments/{id}/connection     直连情报（≤5min 契约，缓存 4min）
    → POST consumer/external-access/{bindingId}/credentials  一次性领取 VK
    → VK 作 Bearer 直调 POST {baseUrl}{routePath}/turn
         builtin：顶层 session_id；ACP：options.runtime.thread_id（信封 version=v1）

纪律（设计文档 §四/§七，评审必查）：
- 无自动降级：gateway 模式任何环节失败 fail-loud（专用错误码），回滚=改 env 重启
- 领取先持久化再使用；持久化失败照用内存值并记 error 日志（宁可轮换不可丢钥）
- 静默禁止：所有 except 带分级日志
- run_id 每次尝试唯一（重复会被网关拒，视为内部 bug fail-loud）
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from plane.license.utils.encryption import decrypt_data, encrypt_data

logger = logging.getLogger("plane.orchestration.direct_call")

# 本地出站绕过系统代理（与 worker._local_opener 同款——macOS Clash 拦 127.0.0.1
# 的老坑，见 httpx 系统代理档案；direct_call 全部内部调用必须走此 opener，
# 12-05 语义对齐评审发现：此前裸 urlopen 会走系统代理）
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

CONNECTION_CACHE_TTL = 240.0  # 契约 ≤5 分钟，留 1 分钟缓冲
_CRED_EXPIRY_MARGIN = 60.0    # 到期前 60s 视为不可用（进行中 turn 的安全边际）
_HTTP_TIMEOUT = 30.0


class DirectCallError(Exception):
    """直调链路专用错误（code 进错误映射表 §六；worker 捕获后转 AgentTurnError）。

    code 集合与设计文档 §六 一一对应；retryable 供上层决定是否进重试梯
    （gateway_credential_expired 等 False——防烧重试预算）。
    """

    def __init__(self, code: str, message: str, detail=None, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail
        self.retryable = retryable


def resolve_connection_safe(workspace_id: str | None):
    """resolve_connection 包装——缺绑定/解密失败抛 RuntimeError（非 DirectCallError），
    直调分支若只 catch DirectCallError 会穿透成通用 agent_error（12-05 错误处理评审
    发现的漏洞）。统一映射为 direct_binding_missing 专属码，技术提示只进 detail
    （日志/DB），用户面由 i18n 码映射人话。
    """
    from .platform_connections import resolve_connection as _rc
    try:
        return _rc(workspace_id)
    except RuntimeError as exc:
        raise DirectCallError("direct_binding_missing", str(exc)) from exc


def _parse_json_response(payload_bytes: bytes) -> dict:
    """响应 JSON 解析——非 JSON 契约漂移 fail-loud 为 contract_mismatch（而非
    裸 JSONDecodeError 穿透成通用码，12-05 评审漏洞 ②）。"""
    try:
        return json.loads(payload_bytes or b"{}")
    except (json.JSONDecodeError, ValueError) as exc:
        raise DirectCallError("connection_contract_mismatch",
                              f"consumer response not JSON: {str(exc)[:200]}") from exc


def call_mode() -> str:
    """双模式开关（strangler 过渡，sunset 见设计文档 §四）。缺省 agwmngr。"""
    return "gateway" if os.environ.get("ORCHESTRATION_AGENT_CALL_MODE", "").strip().lower() == "gateway" else "agwmngr"


# ── 直连情报 ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DirectConnection:
    base_url: str      # 网关数据面地址（含协议）
    route_path: str    # agent 路由前缀
    binding_id: str    # 外部访问绑定（VK 领取用）
    application_id: str      # 应用 id（自助签发 members/applications/{appId} 路径用）
    expires_at: float  # 情报有效期（monotonic 不可靠跨进程，存 wall epoch）


_CONN_LOCK = threading.Lock()
_CONN_CACHE: dict[str, tuple[float, DirectConnection]] = {}


def invalidate_connection_cache(workspace_key: str | None = None) -> None:
    with _CONN_LOCK:
        if workspace_key is None:
            _CONN_CACHE.clear()
        else:
            _CONN_CACHE.pop(workspace_key, None)


def connection_info(conn, deployment_id: str, *, workspace_key: str = "", force: bool = False) -> DirectConnection:
    """直连情报（GET consumer/deployments/{id}/connection，4 分钟进程内缓存）。

    契约原因映射：not_authorized→绑定失效；deployment_not_ready→可重试；
    key_unavailable→密钥不可用（均设计文档 §六）。

    force=True：绕过缓存强制重取——撤销/删除要拿最新 configurationVersion，
    吃缓存会撞版本冲突（12-08 凭据自助）。
    """
    key = f"{workspace_key}:{deployment_id}"
    now = time.time()
    if not force:
        with _CONN_LOCK:
            hit = _CONN_CACHE.get(key)
            if hit and now - hit[0] < CONNECTION_CACHE_TTL:
                return hit[1]

    url = (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
           f"/consumer/deployments/{deployment_id}/connection")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {conn.token}"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "connection") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"connection info unreachable: {exc}") from exc

    base_url = str(payload.get("baseUrl") or "").rstrip("/")
    route_path = str(payload.get("routePath") or "")
    binding_id = str(payload.get("bindingId") or "")
    application_id = str(payload.get("applicationId") or "")
    if not (base_url.startswith("http://") or base_url.startswith("https://")) or not route_path or not binding_id:
        # 契约漂移 fail-loud：响应形状与 ExternalConnection DTO 不符
        raise DirectCallError("connection_contract_mismatch",
                              f"connection payload missing baseUrl/routePath/bindingId: {str(payload)[:200]}")
    info = DirectConnection(base_url=base_url, route_path=route_path, binding_id=binding_id,
                            application_id=application_id, expires_at=now + CONNECTION_CACHE_TTL)
    with _CONN_LOCK:
        _CONN_CACHE[key] = (now, info)
    return info


def _map_consumer_error(exc: urllib.error.HTTPError, phase: str, *, detail: str | None = None) -> DirectCallError:
    """consumer 端 4xx/5xx → 设计文档 §六 错误码（body 带真因，不留状态码短语）。

    detail 可由调用方预读传入——HTTPError 的 body 只能读一次，若调用方已读过
    （如 _claim_by_deployment_via_api 先读判 404），这里再读会读到空串、漏掉
    「already delivered」等真因（12-09 实测 409 被兜成 gateway_rejected）。
    """
    if detail is None:
        try:
            detail = exc.read().decode(errors="replace")[:300]
        except OSError:
            detail = ""
    reasons = ""
    try:
        reasons = ",".join(json.loads(detail).get("reasons") or json.loads(detail).get("unavailableReasons") or [])
    except (json.JSONDecodeError, AttributeError, ValueError):
        pass
    if "already delivered" in detail:
        # 12-05 本地实测：领取不可重放（响应丢失即丢钥）——语义=需管理员轮换
        return DirectCallError("gateway_credential_expired",
                               f"credential already delivered (response lost); rotation required: {detail}")
    if "not_authorized" in reasons or exc.code in (401, 403):
        return DirectCallError("direct_binding_unauthorized",
                               f"consumer {phase} rejected (HTTP {exc.code}): {detail}")
    if "deployment_not_ready" in reasons:
        return DirectCallError("deployment_not_ready", f"deployment not ready: {detail}", retryable=True)
    if "key_unavailable" in reasons:
        return DirectCallError("gateway_credential_unavailable",
                               f"access key unavailable: {detail}")
    if exc.code == 404:
        return DirectCallError("direct_binding_missing",
                               f"consumer {phase} not found (binding/deployment 未开通): {detail}")
    if exc.code == 429:
        return DirectCallError("rate_limit", f"consumer rate limited: {detail}", retryable=True)
    if "verified external credential required" in detail:
        # 12-05 阿里云实证：绑定 active 但凭据未完成网关验证——管理员操作，
        # 用户"稍后重试"没用（模糊提示误导性正是此场景引发的 redesign）
        return DirectCallError("gateway_credential_pending",
                               f"credential not yet verified: {detail}")
    if exc.code >= 500:
        return DirectCallError("gateway_server_error",
                               f"consumer {phase} server error HTTP {exc.code}: {detail}", retryable=True)
    return DirectCallError("gateway_rejected", f"consumer {phase} HTTP {exc.code}: {detail}")


def resolve_deployment(conn, agent_definition_id: str) -> tuple[str, str]:
    """gateway 模式部署解析（12-09）：应用令牌可访问管理面 /deployments，列
    「所有」部署（含无凭证的新实例），配 /agents/{id}/releases 取 runtimeType。

    consumer 目录只列「有凭证」的部署，新实例（无凭证）会被漏掉、resolve 选到
    旧版，自助签触发死循环。切 /deployments 后新实例也在列表里，自助签有触发点。
    返回 (deployment_id, runtime_type)；未部署按 §六 报错。
    """
    url = f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}/deployments"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {conn.token}"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "deployments") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"deployments unreachable: {exc}") from exc

    # 多 active 是治理残留，取 appliedReleaseNumber 最大者——永远驱动最新发布。
    candidates = [d for d in (payload.get("items") or [])
                  if d.get("definitionId") == agent_definition_id
                  and str(d.get("lifecycleState", "")).lower() == "active"]
    if not candidates:
        raise DirectCallError("not_deployed", f"no active deployment for agent {agent_definition_id}")
    best = max(candidates, key=lambda d: int(d.get("appliedReleaseNumber") or 0))

    # runtimeType：按 appliedReleaseNumber 查 release 快照（snapshot.runtime.type，
    # 发布快照是「部署那一刻」的权威值）。
    release_number = str(best.get("appliedReleaseNumber") or "")
    release_url = (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
                   f"/agents/{agent_definition_id}/releases")
    req = urllib.request.Request(release_url, headers={"Authorization": f"Bearer {conn.token}"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            releases_payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "releases") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"releases unreachable: {exc}") from exc

    release = next((r for r in (releases_payload.get("items") or [])
                    if str(r.get("number")) == release_number), None)
    runtime_type = str((((release or {}).get("snapshot") or {}).get("runtime") or {}).get("type") or "").lower()
    if runtime_type not in ("builtin", "acp"):
        raise DirectCallError("configuration_error",
                              f"cannot resolve runtime type for {agent_definition_id} "
                              f"(release {release_number}): {runtime_type or 'missing'}")
    return str(best.get("id", "")), runtime_type


# ── VK 领取与持久化 ─────────────────────────────────────────────────────────

def _claim_via_api(conn, binding_id: str) -> tuple[str, str, float]:
    """POST consumer/external-access/{bindingId}/credentials 一次性领取。

    返回 (bearer, credential_id, expires_epoch)。响应丢失/不可重放由管理端轮换
    兜底（设计文档 §三 ⚠ 过渡缓解）。
    """
    url = (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
           f"/consumer/external-access/{binding_id}/credentials")
    req = urllib.request.Request(url, method="POST", data=b"{}",
                                 headers={"Authorization": f"Bearer {conn.token}",
                                          "Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "credential claim") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"credential claim unreachable: {exc}") from exc
    return _parse_claim_payload(payload)


def _claim_by_deployment_via_api(conn, deployment_id: str) -> tuple[str, str, float] | None:
    """POST consumer/deployments/{deploymentId}/credentials——按部署一次性领取
    （agwmngr v30+ 新端点，2026-12-06）。

    为什么需要它：旧端点 `external-access/{bindingId}/credentials` 需要
    bindingId，而全链唯一取 bindingId 的 connection 接口又要求「凭据已交付」
    ——新租户首跑死锁。上游 v30 增加按部署领取闭环。
    网关尚无该路由（旧版本 404 route not found）→ 返回 None，调用方回退旧路径。
    """
    url = (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
           f"/consumer/deployments/{deployment_id}/credentials")
    req = urllib.request.Request(url, method="POST", data=b"{}",
                                 headers={"Authorization": f"Bearer {conn.token}",
                                          "Content-Type": "application/json"})
    try:
        with _OPENER.open(req, timeout=_HTTP_TIMEOUT) as response:
            payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode(errors="replace")[:200]
        except OSError:
            pass
        if exc.code == 404 and "API route not found" in detail:
            return None  # 旧网关无此路由 → 回退旧路径（会按 pending 报出真实状态）
        raise _map_consumer_error(exc, "credential claim (by deployment)", detail=detail) from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"credential claim unreachable: {exc}") from exc
    return _parse_claim_payload(payload)


def _parse_claim_payload(payload: dict) -> tuple[str, str, float]:
    bearer = str(payload.get("bearer") or "")
    if not bearer:
        raise DirectCallError("connection_contract_mismatch",
                              f"claim payload missing bearer: {str(payload)[:200]}")
    credential = payload.get("credential") or {}
    credential_id = str(credential.get("id") or "")
    # expiresAt 必须存在且可解析（契约 ≤30 天，实测恒在）——缺失/畸形=契约漂移，
    # 静默当 0 会致每次 turn 都重领撞「already delivered」连环错（12-05 复审）
    expires_at = credential.get("expiresAt")
    if not isinstance(expires_at, str) or not expires_at:
        raise DirectCallError("connection_contract_mismatch",
                              f"claim credential missing expiresAt: {str(credential)[:200]}")
    try:
        expires_epoch = time.mktime(time.strptime(expires_at[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError as exc:
        raise DirectCallError("connection_contract_mismatch",
                              f"claim credential malformed expiresAt {expires_at!r}") from exc
    return bearer, credential_id, expires_epoch


def claim_credential(conn, workspace_id: str, deployment_id: str, binding_id: str | None = None,
                     *, force_refresh: bool = False) -> str:
    """取该 (workspace, deployment) 的 VK：库内有效→解密返回；否则领取+持久化。

    领取路径（12-06 首次死锁修复）：
    - **无 binding_id 时**先按部署领取（v30 新端点）——首次使用的唯一通路：
      旧端点需 bindingId，而 bindingId 只能从 connection 取，connection 又要求
      凭据已交付，新租户首跑必死锁。
    - 旧网关（404 路由）→ 回退绑定路径，由调用方先取 connection 拿 bindingId。
    持久化失败：照用内存值（宁可轮换不可丢钥），error 日志留痕。
    force_refresh：直调收到 401 后调用——标记旧记录失效重领一次（管理员轮换后
    新版本可领；仍失败则按过期报错，不烧重试）。
    """
    from django.utils import timezone as dj_tz
    from .models import DirectCallCredential

    now = time.time()
    row = DirectCallCredential.objects.filter(
        workspace_id=workspace_id, deployment_id=deployment_id).first()
    if not force_refresh and row and row.bearer_encrypted and row.expires_at \
            and row.expires_at.timestamp() - now > _CRED_EXPIRY_MARGIN:
        try:
            return decrypt_data(row.bearer_encrypted)
        except Exception as exc:  # noqa: BLE001 —— 解密失败按需重领，日志留痕
            logger.error("direct_call 凭据解密失败（将重领）deploy=%s: %s", deployment_id, exc)

    # 领取顺序（12-09 修正）：先「按部署领取」领已存在的凭证（手动签发场景），
    # 领不到（真没凭证——新实例）才「自助签发」再领。旧逻辑先自助签，手动签发时
    # 撞「部署已占用」而领不到、连接报「verified external credential required」。
    claimed = None
    if not binding_id:
        try:
            claimed = _claim_by_deployment_via_api(conn, deployment_id)
        except DirectCallError as exc:
            # direct_binding_missing = 该部署尚无凭证（新实例）→ 自助签兜底；
            # 其它错误（凭据待验证等）直接抛
            if exc.code != "direct_binding_missing":
                raise

    # 自助签发（领不到才签）：新实例（无历史凭证）→ 签一张新的再领。
    # 幂等：deterministic request_key（同 deployment 重放同一次签发）。
    if claimed is None and not binding_id and not row and conn.application_id:
        from .credential_lifecycle import issue_credential
        expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 30 * 86400))
        new_binding = issue_credential(conn, conn.application_id, deployment_id,
                                       expires_at, f"issue:{deployment_id}")
        binding_id = str(new_binding.get("id") or "")

    # 已知 bindingId（401 重领传入 / 历史行留存）优先走绑定路径
    if not binding_id and row and row.binding_id:
        binding_id = row.binding_id

    # 按部署领取领不到、也没有 binding_id → 明确报错
    if claimed is None and not binding_id:
        raise DirectCallError(
            "gateway_credential_pending",
            "首次领取需要按部署领取端点（agwmngr v30+）；当前网关无此路由"
            "——请升级网关或由管理员完成首次凭据交付")

    if claimed is not None:
        bearer, credential_id, expires_epoch = claimed
        stored_binding = ""
    else:
        bearer, credential_id, expires_epoch = _claim_via_api(conn, binding_id)
        stored_binding = binding_id
    try:
        expires_dt = dj_tz.make_aware(dj_tz.datetime.fromtimestamp(expires_epoch)) if expires_epoch else None
        DirectCallCredential.objects.update_or_create(
            workspace_id=workspace_id, deployment_id=deployment_id,
            defaults={"binding_id": stored_binding or "", "credential_id": credential_id,
                      "bearer_encrypted": encrypt_data(bearer),
                      "expires_at": expires_dt})
    except Exception as exc:  # noqa: BLE001 —— 持久化失败照用（设计 §三：宁可轮换不可丢钥）
        logger.error("direct_call 凭据持久化失败（本次照用内存值，建议管理员轮换）"
                     " deploy=%s: %s", deployment_id, exc)
    return bearer


# ── 直调 turn 组装 ──────────────────────────────────────────────────────────

def build_turn_url(info: DirectConnection) -> str:
    return f"{info.base_url}{info.route_path}/turn"


def build_turn_payload(*, prompt: str, session_hint: str, runtime_type: str) -> dict:
    """北向 TurnRequest（decode.go 严格白名单实证，12-05 本地实测校准）：

    - 顶层仅 input/session_id/permission/options——**run_id 不可传**（网关自生成，
      调用方传即 unknown field 拒绝）；审计等价由 session/thread 键承载（我们的
      会话键=execution:node:attempt，网关 usage span 可见，相关性不丢）
    - builtin=顶层 session_id；ACP=options.runtime.thread_id（version=v1 信封必带）
    """
    if runtime_type == "acp":
        return {"input": prompt,
                "options": {"version": "v1", "runtime": {"thread_id": session_hint}}}
    return {"input": prompt, "session_id": session_hint}


def map_gateway_http_error(exc: urllib.error.HTTPError) -> DirectCallError:
    """网关 turn 的 4xx/5xx → §六 映射（401 专属——不进重试梯）。"""
    try:
        detail = exc.read().decode(errors="replace")[:300]
    except OSError:
        detail = ""
    if exc.code == 401:
        return DirectCallError("gateway_credential_expired", f"gateway 401: {detail}")
    if exc.code == 403:
        return DirectCallError("gateway_route_forbidden", f"gateway 403: {detail}")
    if exc.code == 429:
        return DirectCallError("rate_limit", f"gateway 429: {detail}", retryable=True)
    if exc.code >= 500:
        return DirectCallError("gateway_server_error",
                               f"gateway server error HTTP {exc.code}: {detail}", retryable=True)
    return DirectCallError("gateway_rejected", f"gateway HTTP {exc.code}: {detail}")
