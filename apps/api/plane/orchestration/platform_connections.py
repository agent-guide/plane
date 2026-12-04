# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行平台连接注册表 + 工作区绑定解析（2026-12-02 定案）。

数据语义（讨论收敛结论，勿改）：
- **租户 = 员工住址**：agent 定义/发布/部署都在租户里。切换租户会把既有
  团队成员/会话/工作流的引用全部孤儿化——所以绑定只发生在「工作区创建」
  时刻（尚无任何引用），**终身不可改**；默认连接同样只在部署时定。
- 连接清单是**部署级决策**：由运维在 env 维护（ORCHESTRATION_CONNECTIONS，
  JSON 列表），Plane 不增删连接、不存秘密进 DB——工作区只保存所选 key。
- 未配 ORCHESTRATION_CONNECTIONS 时合成单条 default（沿用 AGWMNGR_* 三个
  env），行为与历史完全一致（部署零改动）。

解析顺序（resolve_connection）：工作区绑定 key → 未绑定用 default。
"""
import json
import os
import threading
from plane.errors import CodedError
from dataclasses import dataclass


@dataclass(frozen=True)
class PlatformConnection:
    key: str
    label: str
    base_url: str
    tenant_id: str
    token: str
    is_default: bool = False


_CACHE_LOCK = threading.Lock()
_CACHE: tuple[float, dict[str, PlatformConnection]] | None = None
_CACHE_TTL = 60.0


def _load_from_env() -> dict[str, PlatformConnection]:
    raw = os.environ.get("ORCHESTRATION_CONNECTIONS", "").strip()
    connections: dict[str, PlatformConnection] = {}
    if raw:
        try:
            items = json.loads(raw)
            seen_default = False
            for item in items if isinstance(items, list) else []:
                key = str(item.get("key") or "").strip()
                base = str(item.get("baseUrl") or item.get("base_url") or "").rstrip("/")
                tenant = str(item.get("tenantId") or item.get("tenant_id") or "").strip()
                token = str(item.get("token") or "").strip()
                if not (key and base and tenant and token):
                    continue  # 残条跳过：清单是运维手写 JSON，坏行不拖垮整体
                is_default = bool(item.get("isDefault")) and not seen_default
                if is_default:
                    seen_default = True
                connections[key] = PlatformConnection(
                    key=key, label=str(item.get("label") or key), base_url=base,
                    tenant_id=tenant, token=token, is_default=is_default)
            # 无显式 default → 首条即默认（清单有序，运维意图明确）
            if connections and not seen_default:
                first = next(iter(connections.values()))
                connections[first.key] = PlatformConnection(
                    **{**first.__dict__, "is_default": True})
        except (json.JSONDecodeError, TypeError):
            connections = {}
    # 未配置清单：沿用旧单连接 env（历史行为）
    if not connections:
        base = os.environ.get("AGWMNGR_BASE_URL", "").rstrip("/")
        tenant = os.environ.get("AGWMNGR_TENANT_ID", "")
        token = os.environ.get("AGWMNGR_TENANT_TOKEN", "")
        if base and tenant and token:
            connections["default"] = PlatformConnection(
                key="default", label=os.environ.get("AGWMNGR_LABEL", "默认平台"),
                base_url=base, tenant_id=tenant, token=token, is_default=True)
    return connections


def _connections() -> dict[str, PlatformConnection]:
    """带 TTL 缓存的清单读取（env 热改后 ≤60s 生效；进程内一致）。"""
    import time as _time
    global _CACHE
    now = _time.monotonic()
    with _CACHE_LOCK:
        if _CACHE and now - _CACHE[0] < _CACHE_TTL:
            return _CACHE[1]
        loaded = _load_from_env()
        _CACHE = (now, loaded)
        return loaded


def reset_cache() -> None:
    """测试用：清缓存。"""
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def list_connections() -> list[PlatformConnection]:
    """连接清单（含凭证——仅服务端内部/测试用）。"""
    return list(_connections().values())


def public_connections() -> list[dict]:
    """对外清单（建工作区表单数据源）：不含任何秘密。"""
    return [{"key": c.key, "label": c.label, "isDefault": c.is_default}
            for c in _connections().values()]


def get_connection(key: str) -> PlatformConnection | None:
    return _connections().get(key)


def default_connection() -> PlatformConnection | None:
    for c in _connections().values():
        if c.is_default:
            return c
    return None


def resolve_connection(workspace_id: str | None) -> PlatformConnection | None:
    """按工作区解析连接：绑定 key → 缺省 default。未配置返回 None
    （调用方保持既有降级路径：目录空态 / turn 报「租户未配置」）。"""
    if workspace_id:
        from .models import WorkspaceOrchestrationBinding
        binding = WorkspaceOrchestrationBinding.objects.filter(
            workspace_id=workspace_id).values_list("connection_key", flat=True).first()
        if binding:
            conn = _connections().get(binding)
            if conn:
                return conn
            # 绑定的 key 已从清单移除（运维删了连接）：显式报缺而非静默落默认，
            # 静默换租户正是本设计要防的事故
            raise CodedError("connection_unconfigured", 
                f"workspace {workspace_id} 绑定的执行平台连接 '{binding}' 已不在部署清单中"
                "（ORCHESTRATION_CONNECTIONS）——请恢复该连接或联系管理员")
    return default_connection()
