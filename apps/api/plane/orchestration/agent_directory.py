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


def _consumer_agents(base: str, token: str, tenant: str) -> list | None:
    """应用凭据可读的消费者目录（管理面 /agents、/deployments 对应用令牌 403）。

    2026-12-06 统一：此前只把 list_catalog 迁到 consumer，名字解析与活跃
    部署解析仍打管理面——生产（应用凭据绑定）必然 403 静默降级，表现为
    agent 成员显示名回退成定义 ID（E2E 实测）。
    失败返回 None，调用方按各自语义降级。
    """
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/consumer/agents?limit=100",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            return json.loads(response.read() or b"{}").get("items") or []
    except Exception as exc:
        logger.debug("消费者目录解析降级（tenant=%s）: %s", tenant, exc)
        return None


def resolve_agent_names(definition_ids, workspace_id: str | None = None) -> dict[str, str]:
    """批量取 agent 显示名（definition id → 发布快照 name，缺名回退定义 ID）。

    未配置或 agwmngr 不可达 → 空映射（调用方自行降级）。
    """
    ids = set(definition_ids)
    if not ids:
        return {}
    cfg = _config(workspace_id)
    if cfg is None:
        return {}
    base, token, tenant = cfg
    items = _consumer_agents(base, token, tenant)
    if items is None:
        return {}
    names: dict[str, str] = {}
    for item in items:
        agent_id = item.get("definitionId")
        if agent_id in ids and item.get("name"):
            names[agent_id] = item["name"]
    return names


def _active_deployment_ids(base: str, token: str, tenant: str) -> set[str] | None:
    """有 active 部署的 agent 定义 id 集合（消费者目录口径：应用已获授权的
    部署）。未部署的 agent 不进入加成员候选（选中后运行时必不可用）。

    口径说明：consumer 只列「授权给本应用」的部署——未授权的定义在此视为
    不可用，与运行时可调用面一致（应用本来也调不到）。拉取失败返回 None
    （调用方降级为不过滤，避免接口抖动清空目录）。
    """
    items = _consumer_agents(base, token, tenant)
    if items is None:
        return None
    active: set[str] = set()
    for item in items:
        for d in item.get("deployments") or []:
            if str(d.get("desiredState", "")).lower() == "active":
                active.add(item.get("definitionId"))
                break
    return active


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
