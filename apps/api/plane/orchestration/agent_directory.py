# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""agwmngr Agent 目录查询（跨服务引用取显示名，读时聚合方案）。

- 凭证按工作区绑定解析（2026-12-04：租户ID+应用凭据随工作区走；
  env AGWMNGR_TENANT_* 仅回填命令用，运行时不读）
- 失败降级：任何异常返回空映射，调用方显示回退值（成员页暂显「—」），
  不影响页面其他数据——agwmngr 可用性不拖垮编排域读路径
- 无缓存（当前读频个位数；将来升级 read-through 缓存只改本模块）
"""

import json
import logging
import os
import urllib.request

logger = logging.getLogger("plane.orchestration.agent_directory")

# macOS 系统代理（Clash 等）会拦截 127.0.0.1 出站——本地直连必须绕过
# （httpx 同款坑：trust_env=False）
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _config(workspace_id: str | None = None) -> tuple[str, str, str] | None:
    """按工作区绑定解析租户凭据（2026-12-04）。目录/名字解析是降级语义：
    缺绑定或解密失败返回 None（页面显示回退值），不拖垮读路径——
    执行路径（turn/invoke）才 fail-loud。"""
    from .platform_connections import resolve_connection
    try:
        conn = resolve_connection(workspace_id)
    except RuntimeError as exc:
        logger.warning("目录读路径降级：连接解析失败（workspace=%s）——缺绑定或凭据不可解: %s",
                       workspace_id, exc)
        return None
    return conn.base_url, conn.token, conn.tenant_id


def resolve_agent_names(definition_ids, workspace_id: str | None = None) -> dict[str, str]:
    """批量取 agent 显示名（definition id → draft.name，缺名回退 slug）。

    未配置或 agwmngr 不可达 → 空映射（调用方自行降级）。
    """
    ids = set(definition_ids)
    if not ids:
        return {}
    cfg = _config(workspace_id)
    if cfg is None:
        return {}
    base, token, tenant = cfg
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/agents",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            items = json.loads(response.read() or b"{}").get("items") or []
    except Exception as exc:
        logger.debug("名字解析降级（返回空映射，tenant=%s）: %s", tenant, exc)
        return {}
    names: dict[str, str] = {}
    for item in items:
        agent_id = item.get("id")
        if agent_id in ids:
            draft = item.get("draft") or {}
            names[agent_id] = draft.get("name") or item.get("slug") or agent_id
    return names


def _active_deployment_ids(base: str, token: str, tenant: str) -> set[str] | None:
    """租户内 lifecycleState=active 的部署所绑定的 agent 定义 id 集合。

    与运行时解析同款口径（chat/worker 的 deployments ∩ definitionId 匹配）：
    目录只回「有活跃部署」的定义，对齐「已发布专家目录」文案——未部署的
    agent 不再进入加成员候选（选中后运行时必 not_deployed，失败后置给用户）。
    拉取失败返回 None（调用方降级为不过滤，避免 deployments 接口抖动清空目录）。
    """
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/deployments",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            items = json.loads(response.read() or b"{}").get("items") or []
    except Exception as exc:
        logger.debug("活跃部署解析降级（tenant=%s）: %s", tenant, exc)
        return None
    return {
        d.get("definitionId") for d in (items or [])
        if str(d.get("lifecycleState", "")).lower() == "active"
    }


def missing_deployments(definition_ids, workspace_id: str | None = None) -> set[str] | None:
    """启动预检（错误面设计 §4.2 fail-fast）：给定 agent 定义哪些没有 active 部署。

    返回缺部署的定义 id 集合；网关未配置/不可达返回 **None**（降级放行——
    预检外呼不能成为启动新单点，运行期 not_deployed 兜底仍在；降级打
    warning 日志可观测）。本次事故根因（12-03 阿里云：定义在、部署漏配，
    33 秒静默失败）的入口修复。
    """
    ids = set(definition_ids)
    if not ids:
        return set()
    cfg = _config(workspace_id)
    if cfg is None:
        import logging
        logging.getLogger("plane.orchestration").warning(
            "preflight_deployment_check degraded: no platform connection configured")
        return None
    base, token, tenant = cfg
    active = _active_deployment_ids(base, token, tenant)
    if active is None:
        import logging
        logging.getLogger("plane.orchestration").warning(
            "preflight_deployment_check degraded: gateway unreachable (tenant=%s)", tenant)
        return None
    return ids - active


def list_catalog(workspace_id: str | None = None) -> list[dict] | None:
    """租户 agent 目录（加成员候选列表）。未配置/不可达 → None（前端显空态）。

    只回有活跃 deployment 的定义（2026-12-03 对齐「已发布专家目录」文案）；
    deployments 接口不可达时降级为全量（宁可多列不可清空）。
    """
    cfg = _config(workspace_id)
    if cfg is None:
        return None
    base, token, tenant = cfg
    # 2026-12-05 直调对齐：改走 consumer 目录——应用令牌是 scoped 凭据，
    # 管理面 agents/deployments 均 403（本地实测第三处走错门）；
    # ConsumerAgent 只含有授权部署的 agent，自带活跃过滤，一次调用取代
    # 旧「管理面 agents + deployments 两跳」。旧服务主体走 consumer 同样可用。
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/consumer/agents",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            items = json.loads(response.read() or b"{}").get("items") or []
    except Exception as exc:
        logger.warning("加成员目录降级（tenant=%s，前端空态）: %s", tenant, exc)
        return None
    return [{
        "id": item.get("definitionId"),
        "name": item.get("name") or item.get("definitionId"),
        "description": item.get("description") or "",
    } for item in items if item.get("deployments")]
