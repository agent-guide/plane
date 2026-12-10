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


def _deployments(base: str, token: str, tenant: str) -> list | None:
    """管理面 /deployments 列「所有」部署（含无凭证的新实例）——应用令牌可访问
    （12-09 resolve 已实证），与 consumer 目录（只列有凭证）口径不同。"""
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/deployments",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            return json.loads(response.read() or b"{}").get("items") or []
    except Exception as exc:
        logger.debug("部署目录解析降级（tenant=%s）: %s", tenant, exc)
        return None


def _latest_release_snapshot(base: str, token: str, tenant: str, definition_id: str) -> dict | None:
    """agent 最新发布快照（name/description 取自快照，部署那一刻的权威值）。"""
    try:
        req = urllib.request.Request(
            f"{base}/api/platform/v1/tenants/{tenant}/agents/{definition_id}/releases",
            headers={"Authorization": f"Bearer {token}"})
        with _opener.open(req, timeout=5) as response:
            items = json.loads(response.read() or b"{}").get("items") or []
        if not items:
            return None
        latest = max(items, key=lambda r: int(r.get("number") or 0))
        return latest.get("snapshot") or {}
    except Exception as exc:
        logger.debug("发布快照解析降级（agent=%s）: %s", definition_id, exc)
        return None


def resolve_agent_names(definition_ids, workspace_id: str | None = None) -> dict[str, str]:
    """批量取 agent 显示名（definition id → 发布快照 name，缺名回退定义 ID）。

    12-10 方向 A：改走 /deployments + releases 快照，覆盖无凭证新实例
    （consumer 只列有凭证部署，新实例取不到名）。未配置/不可达 → 空映射。
    """
    ids = set(definition_ids)
    if not ids:
        return {}
    cfg = _config(workspace_id)
    if cfg is None:
        return {}
    base, token, tenant = cfg
    deployments = _deployments(base, token, tenant)
    if deployments is None:
        return {}
    active = {d.get("definitionId") for d in deployments
              if str(d.get("lifecycleState", "")).lower() == "active"}
    names: dict[str, str] = {}
    for did in ids & active:
        snap = _latest_release_snapshot(base, token, tenant, did) or {}
        if snap.get("name"):
            names[did] = snap["name"]
    return names


def _active_deployment_ids(base: str, token: str, tenant: str) -> set[str] | None:
    """有 active 部署的 agent 定义 id 集合。未部署的 agent 不进入加成员候选
    （选中后运行时必不可用）。

    12-10 方向 A：改走管理面 /deployments（列所有部署，含无凭证新实例），
    对齐 resolve 口径——consumer 只列「有凭证」部署，新实例会被漏报缺部署、
    预检误拦。拉取失败返回 None（调用方降级为不过滤）。
    """
    items = _deployments(base, token, tenant)
    if items is None:
        return None
    active: set[str] = set()
    for d in items:
        if str(d.get("lifecycleState", "")).lower() == "active":
            did = d.get("definitionId")
            if did:
                active.add(did)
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

    只回有活跃 deployment 的定义（2026-12-03 对齐「已发布专家目录」文案）。
    12-10 方向 A：改走管理面 /deployments 列所有 active 部署（含无凭证新实例）
    + releases 快照取 name/description——consumer 只列「有凭证」部署，新实例
    漏掉 → 加不进团队 → 自助签死锁。
    """
    cfg = _config(workspace_id)
    if cfg is None:
        return None
    base, token, tenant = cfg
    deployments = _deployments(base, token, tenant)
    if deployments is None:
        return None
    active_ids: list[str] = []
    for d in deployments:
        if str(d.get("lifecycleState", "")).lower() == "active":
            did = d.get("definitionId")
            if did and did not in active_ids:
                active_ids.append(did)
    catalog: list[dict] = []
    for did in active_ids:
        snap = _latest_release_snapshot(base, token, tenant, did) or {}
        catalog.append({
            "id": did,
            "name": snap.get("name") or did,
            "description": snap.get("description") or "",
        })
    return catalog
