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
import calendar
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone

from django.db import DatabaseError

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
        # 领取不可重放（上游一次性交付）。走到这里 = 钥匙已交付但本系统没有留存
        # （交付响应丢失 / 落库失败），只能由管理员轮换出新的一把。语义是「钥匙
        # 丢了」而不是「钥匙过期」——此前混入 gateway_credential_expired，管理员照
        # 「连接已过期」的提示去轮换，实际是在作废别处正在用的钥匙（2026-12-15）
        return DirectCallError("gateway_credential_unclaimed",
                               f"credential already delivered but not retained; rotation required: {detail}")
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
    if phase == "connection" and exc.code == 409:
        return DirectCallError("connection_verification_failed",
                               f"consumer connection verification rejected (HTTP 409): {detail}")
    if "verified external credential required" in detail:
        # 12-05 阿里云实证：绑定 active 但凭据未完成网关验证——管理员操作，
        # 用户"稍后重试"没用（模糊提示误导性正是此场景引发的 redesign）
        return DirectCallError("gateway_credential_pending",
                               f"credential not yet verified: {detail}")
    if exc.code >= 500:
        return DirectCallError("gateway_server_error",
                               f"consumer {phase} server error HTTP {exc.code}: {detail}", retryable=True)
    return DirectCallError("gateway_rejected", f"consumer {phase} HTTP {exc.code}: {detail}")


# 运行时类型缓存：部署列表每次刷新以跟上发版；release 快照不可变，类型按
# (deployment_id, release_ref) 缓存。原 worker 代理路径的缓存语义上移到唯一入口。
_RUNTIME_CACHE: dict[tuple[str, str], str] = {}
_RUNTIME_CACHE_LOCK = threading.Lock()


def resolve_deployment(conn, agent_definition_id: str, *, opener=None) -> tuple[str, str]:
    """部署与运行时解析（AgentTurnClient 的唯一部署入口）。

    应用令牌可访问管理面 /deployments，列「所有」部署（含无凭证的新实例），
    配 /agents/{id}/releases 取 runtimeType。consumer 目录只列「有凭证」的部署，
    新实例会被漏掉、resolve 选到旧版，自助签触发死循环。

    opener 由 AgentTurnClient 统一注入，便于传输层共用出站与测试接缝。
    返回 (deployment_id, runtime_type)；未部署按 §六 报错。
    """
    client = opener or _OPENER
    url = f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}/deployments"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {conn.token}"})
    try:
        with client.open(req, timeout=_HTTP_TIMEOUT) as response:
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

    # runtimeType：按 appliedReleaseNumber（新契约）或 appliedReleaseId（旧契约）
    # 查 release 快照；snapshot.runtime.type 是「部署那一刻」的权威值。
    release_ref = str(best.get("appliedReleaseNumber") or best.get("appliedReleaseId") or "")
    cache_key = (str(best.get("id") or ""), release_ref)
    with _RUNTIME_CACHE_LOCK:
        cached = _RUNTIME_CACHE.get(cache_key)
    if cached:
        return str(best.get("id", "")), cached
    release_url = (f"{conn.base_url}/api/platform/v1/tenants/{conn.tenant_id}"
                   f"/agents/{agent_definition_id}/releases")
    req = urllib.request.Request(release_url, headers={"Authorization": f"Bearer {conn.token}"})
    try:
        with client.open(req, timeout=_HTTP_TIMEOUT) as response:
            releases_payload = _parse_json_response(response.read())
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "releases") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"releases unreachable: {exc}") from exc

    release = next((r for r in (releases_payload.get("items") or [])
                    if str(r.get("number")) == release_ref or r.get("id") == release_ref), None)
    runtime_type = str((((release or {}).get("snapshot") or {}).get("runtime") or {}).get("type") or "").lower()
    if runtime_type not in ("builtin", "acp"):
        raise DirectCallError("configuration_error",
                              f"cannot resolve runtime type for {agent_definition_id} "
                              f"(release {release_ref or 'N/A'}): {runtime_type or 'missing'}")
    with _RUNTIME_CACHE_LOCK:
        _RUNTIME_CACHE[cache_key] = runtime_type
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
        # 上游给的是 UTC（...Z），必须按 UTC 解析。time.mktime 按本地时区解释，
        # 非 UTC 机器上到期时间会整体偏移一个时区（2026-12-15 修正）
        expires_epoch = calendar.timegm(time.strptime(expires_at[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError as exc:
        raise DirectCallError("connection_contract_mismatch",
                              f"claim credential malformed expiresAt {expires_at!r}") from exc
    return bearer, credential_id, expires_epoch


def _credential_scope(conn, deployment_id: str, workspace_id: str | None = None) -> tuple[str, str, str]:
    """凭据归属键 (application_id, tenant_id, deployment_id)——与上游一致。

    上游一张数据凭证属于「应用 × 租户 × 部署」且只交付一次，不含工作区：绑定
    同一租户与应用的多个工作区是同一个调用方，必须共用同一把钥匙。

    历史回填的工作区可能尚未记录 application_id。空值**不能**当成同一应用：
    不同应用若据此合并，会把甲应用的钥匙误用于乙应用。未知期间退化为
    `workspace:<工作区 id>` 隔离保存；补录真实应用 ID 后由 _scope_row 收编到真实归属。
    """
    application_id = str(conn.application_id or "")
    if not application_id:
        if not workspace_id:
            raise DirectCallError(
                "configuration_error",
                "credential application_id is missing and workspace_id is unavailable")
        application_id = f"workspace:{workspace_id}"
    return application_id, str(conn.tenant_id or ""), str(deployment_id)


def _row_is_usable(row, now: float) -> bool:
    """库内行可直接复用的条件：有密文、未进入到期前安全边际。"""
    return bool(row and row.bearer_encrypted and row.expires_at
                and row.expires_at.timestamp() - now > _CRED_EXPIRY_MARGIN)


# 按部署领取的这些失败 = 「该部署对本应用尚无绑定」→ 允许自助签发
_ISSUEABLE_CODES = frozenset({"direct_binding_missing"})

# 领取互斥锁的最长等待：正常领取是秒级；到上限说明持锁方卡住（上游无响应等）。
# 宁可让本次调用失败并报可重试的错误，也不把 worker 线程无限期钉在这里
_CLAIM_LOCK_WAIT_S = 20.0


def claim_credential(conn, workspace_id: str, deployment_id: str, binding_id: str | None = None,
                     *, force_refresh: bool = False) -> str:
    """取该 (application, tenant, deployment) 的 VK：库内有效→解密返回；否则领取+持久化。

    归属键与上游一致（见 _credential_scope）：同一应用下的**所有工作区**共用一行
    ——任何工作区领过的钥匙，其余工作区直接复用，不再各自去领（上游一次性交付，
    各领各的必撞 already delivered）。

    领取路径（12-06 首跑死锁修复）：
    - **无 binding_id 时**先按部署领取（v30 新端点）——首次使用的唯一通路：旧端点
      需 bindingId，而 bindingId 只能从 connection 取，connection 又要求凭据已交付。
    - 旧网关（404 路由）→ 回退绑定路径，由调用方先取 connection 拿 bindingId。
    自助签发只在「上游确认该部署对本应用尚无绑定」时触发；already delivered 说明
    绑定与凭证都在，绝不能再签。
    并发：去上游领之前先取归属键级互斥锁——一次性交付只允许一个调用方去领。
    持久化失败：照用内存值（宁可轮换不可丢钥），error 日志留痕。
    force_refresh：直调收到 401 后调用——重领一次（管理员轮换后新版本可领；仍失败
    则按过期报错，不烧重试）。
    """
    scope = _credential_scope(conn, deployment_id, workspace_id)
    row = _scope_row(scope, workspace_id=workspace_id)
    if not force_refresh and _row_is_usable(row, time.time()):
        try:
            return decrypt_data(row.bearer_encrypted)
        except Exception as exc:  # noqa: BLE001 —— 解密失败按需重领，日志留痕
            logger.error("direct_call 凭据解密失败（将重领）deploy=%s: %s", deployment_id, exc)
    return _claim_exclusive(conn, scope, workspace_id, deployment_id, binding_id,
                            force_refresh=force_refresh)


def _claim_exclusive(conn, scope: tuple[str, str, str], workspace_id: str, deployment_id: str,
                     binding_id: str | None, *, force_refresh: bool) -> str:
    """持归属键锁领取：锁内复查 → 上游领取 → 落库。"""
    try:
        lock = _claim_lock(scope)
    except DatabaseError as exc:
        raise DirectCallError("gateway_credential_unavailable",
                              f"credential claim lock unavailable: {exc}", retryable=True) from exc

    with lock:
        # 拿到锁后再查一次：等锁期间别的调用方可能已领好落库——直接复用，不再去
        # 上游。401 重领除外：库里的那把已确认失效，必须换新的
        row = _scope_row(scope, workspace_id=workspace_id)
        if not force_refresh and _row_is_usable(row, time.time()):
            try:
                return decrypt_data(row.bearer_encrypted)
            except Exception as exc:  # noqa: BLE001 —— 解密失败按需重领，日志留痕
                logger.error("direct_call 凭据解密失败（将重领）deploy=%s: %s", deployment_id, exc)

        claimed = None
        if not binding_id:
            try:
                claimed = _claim_by_deployment_via_api(conn, deployment_id)
            except DirectCallError as exc:
                # 只有「该部署对本应用尚无绑定」才允许自助签发（见 _ISSUEABLE_CODES）
                if exc.code not in _ISSUEABLE_CODES:
                    raise

        # 自助签发（领不到才签）：新实例（上游无历史绑定）→ 签一张新的再领。
        # 幂等：deterministic request_key（同 deployment 重放同一次签发）。
        if claimed is None and not binding_id and not row and conn.application_id:
            from .credential_lifecycle import issue_credential
            expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 30 * 86400))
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

        expires_dt = datetime.fromtimestamp(expires_epoch, tz=timezone.utc) if expires_epoch else None
        try:
            _store(scope, workspace_id, stored_binding, credential_id, bearer, expires_dt)
        except DatabaseError as exc:
            # 只吞数据库类故障：持久化失败照用内存值（设计 §三：宁可轮换不可丢钥）。
            # 编程错误不在此列、必须抛出——否则「钥匙领到了却没存下来」会被伪装成
            # 一次成功调用，下一轮必撞 already delivered
            logger.error("direct_call 凭据持久化失败（本次照用内存值，建议管理员轮换）"
                         " deploy=%s: %s", deployment_id, exc)
        return bearer


def _scope_row(scope: tuple[str, str, str], *, workspace_id: str | None = None):
    """按归属键取凭据行；补录应用 ID 后收编此前的隔离行。

    `application_id` 未知时，钥匙按 workspace:<id> 隔离。后来工作区补录真实
    应用 ID，说明该钥匙的真实归属已经明确：把同一 (tenant, deployment) 的隔离行
    改到真实应用键下，同应用的其他工作区即可复用，无需再次领取/轮换。
    若真实键下已有行，则直接采用它，不覆盖。
    """
    from django.db import IntegrityError, transaction
    from .models import DirectCallCredential

    row = DirectCallCredential.objects.filter(
        application_id=scope[0], tenant_id=scope[1], deployment_id=scope[2]).first()
    if row or not workspace_id:
        return row
    legacy_application_id = f"workspace:{workspace_id}"
    if scope[0] == legacy_application_id:
        return None
    legacy = DirectCallCredential.objects.filter(
        application_id=legacy_application_id, tenant_id=scope[1], deployment_id=scope[2]).first()
    if not legacy:
        return None
    try:
        with transaction.atomic():
            DirectCallCredential.objects.filter(
                id=legacy.id, application_id=legacy_application_id,
            ).update(application_id=scope[0])
    except IntegrityError:
        # 并发下另一调用方已建立真实键：采用已有行，不覆盖。
        winner = DirectCallCredential.objects.filter(
            application_id=scope[0], tenant_id=scope[1], deployment_id=scope[2]).first()
        if winner:
            return winner
        raise
    return DirectCallCredential.objects.get(id=legacy.id)


def _store(scope: tuple[str, str, str], workspace_id: str, binding_id: str, credential_id: str,
           bearer: str, expires_dt) -> None:
    """落库（先持久化再使用，设计 §三）。唯一约束兜底无锁后端的并发重复插入。"""
    from django.db import IntegrityError, transaction
    from .models import DirectCallCredential

    try:
        with transaction.atomic():
            DirectCallCredential.objects.update_or_create(
                application_id=scope[0], tenant_id=scope[1], deployment_id=scope[2],
                defaults={"binding_id": binding_id or "", "credential_id": credential_id,
                          "bearer_encrypted": encrypt_data(bearer),
                          "expires_at": expires_dt, "workspace_id": workspace_id})
    except IntegrityError:
        # 无锁后端下两方同时首领：唯一约束只放一个插入。不覆盖胜出方的钥匙
        # （本次领到的与它是同一把的一次性交付物），采用库里的
        winner = _scope_row(scope)
        if not (winner and winner.bearer_encrypted):
            raise


_LOCK_ALIAS = "orchestration_lock"


def _claim_lock(scope: tuple[str, str, str]):
    """领取互斥锁：同一归属键同一时刻只允许一个调用方去上游领。

    为什么不能用行锁：首次领取时行还不存在，SELECT ... FOR UPDATE 锁不住
    「不存在的行」。上游凭证是一次性交付——两个调用方同时去领，上游只交付一次；
    万一上游放宽，就会多出一把没人保存的钥匙。所以在**去上游之前**先抢锁。

    粒度 = 归属键（应用 × 租户 × 部署），不同员工/应用互不阻塞。

    实现 = 独立连接上的 PostgreSQL **会话级**咨询锁。为什么必须是独立连接：事务级
    咨询锁的寿命绑定在事务上，调用方若处于外层事务中，内层 atomic() 只是保存点，
    锁会被拖到整个事务结束才释放（即整个 turn 的时长），把同一员工的所有并发调用
    串行卡死且不报任何错（12-15 实测）。正确性不能依赖「调用方不在事务里」这个
    没写下来的前提。独立连接不参与业务事务：with 退出即 unlock；进程崩溃时连接
    断开、PostgreSQL 自动释放，不留死锁。连接别名在 settings 声明
    （DATABASES["orchestration_lock"]），与 default 同库。

    等待有上限（_CLAIM_LOCK_WAIT_S，经 lock_timeout）：超时报 gateway_credential_unavailable
    （可观测、可重试），不无限阻塞 worker 线程。
    非 PostgreSQL 后端无咨询锁，退化为无锁，由唯一约束兜底。
    """
    from django.db import connections

    if connections[_LOCK_ALIAS].vendor != "postgresql":
        return nullcontext()
    lock_id = int.from_bytes(hashlib.sha1("|".join(scope).encode("utf-8")).digest()[:8],
                             "big", signed=True)

    @contextmanager
    def _session_lock():
        conn = connections[_LOCK_ALIAS]
        with conn.cursor() as cursor:
            cursor.execute("SELECT set_config('lock_timeout', %s, false)",
                           [f"{int(_CLAIM_LOCK_WAIT_S * 1000)}ms"])
            try:
                cursor.execute("SELECT pg_advisory_lock(%s)", [lock_id])
            finally:
                cursor.execute("SELECT set_config('lock_timeout', '0', false)")
        try:
            yield
        finally:
            # 显式释放。这里**不**关闭连接：锁已由 unlock 释放，而「连接断开时
            # 服务端自动释放会话锁」是 PostgreSQL 对会话级锁的固有保证——即使
            # unlock 这条语句本身发不出去（连接已坏），断连也会释放。
            # 主动 close() 是冗余的，且有害：连接由 Django 管理（请求/任务结束时
            # 自行关闭），中途关闭会破坏 Django TestCase 的事务，也会让每次领取
            # 都重新建连。
            with conn.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [lock_id])

    return _session_lock()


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


def reclaim_after_401(conn_factory, workspace_id: str, deployment_id: str, binding_id: str | None) -> str:
    """网关 401 后的重领（会话路径与工作卡路径共用的唯一实现）。

    失败时**保留真因**，不压成 gateway_credential_expired：
      - 上游说钥匙没留存 → gateway_credential_unclaimed（找管理员重置）
      - 授权被撤销       → direct_binding_unauthorized（找管理员重新开通）
      - 网关/平台不可达  → gateway_unreachable（**可重试**——用户该重试，而不是
        被误导去找管理员；压成「过期」会白白烧掉一次自动重试的机会，还让管理员
        去做一件没用的事）
    仅「重领成功后重试 turn 仍被拒」才由调用方按原 401 归因报过期。
    """
    # DirectCallError 原样上抛（claim_credential 内部已按设计 §六 归因）。
    # 兜底：若上游的 HTTP 拒绝没在内部归因就漏到这里（409/403/404…），必须按
    # _map_consumer_error 归到对应专属码——上游明确拒绝不是「不可达」，报成可重试
    # 的 unreachable 会让用户去重试一个注定失败的请求。只有传输层故障才是不可达。
    try:
        return claim_credential(conn_factory(), workspace_id, deployment_id, binding_id,
                                force_refresh=True)
    except urllib.error.HTTPError as exc:
        raise _map_consumer_error(exc, "credential reclaim") from exc
    except OSError as exc:
        raise DirectCallError("gateway_unreachable", f"credential reclaim unreachable: {exc}",
                              retryable=True) from exc

