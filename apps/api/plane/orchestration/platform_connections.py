# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""工作区租户凭据解析（2026-12-04 定案：创建时填写租户ID+应用凭据）。

数据语义（讨论收敛，勿改）：
- 租户 = 员工住址：agent 定义/发布/部署都在租户里，换绑定=孤儿化既有
  团队/会话/流程引用——绑定只发生在工作区创建时刻，tenant_id 终身不可改；
  凭据可轮换（换钥匙≠换房子）。
- 凭据 = agwmngr 管理端签发的**应用凭据**（租户下建应用即发，一次性显示）；
  Plane 只在绑定里存 Fernet 加密后的 token，API 只写不回显。
- 运行时**只看绑定，无 fallback 分支**：缺绑定显式报错并指引回填命令
  （漏 runbook 步骤立刻暴露，不静默走旧 env 路径掩盖）。
- env 只在两个入口被读：创建回填命令 backfill_workspace_bindings（历史对齐）
  与平台地址 AGWMNGR_BASE_URL（一套部署对应一个 agwmngr 平台）。
"""
import os
import threading
from dataclasses import dataclass

from plane.license.utils.encryption import decrypt_data, encrypt_data


@dataclass(frozen=True)
class TenantConnection:
    base_url: str
    tenant_id: str
    token: str
    application_id: str = ""  # 自助签发用（12-08）


_MISSING_HINT = (
    "工作区缺少执行平台租户绑定——历史工作区请运行"
    " `python manage.py backfill_workspace_bindings` 以 env 值对齐；"
    "新工作区在创建时必须填写租户 ID 与应用凭据"
)

# 绑定解密结果进程内短缓存（60s）：turn/invoke 高频调用不必每次解密
_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, tuple[float, TenantConnection]] = {}
_CACHE_TTL = 60.0


def _base_url() -> str:
    base = os.environ.get("AGWMNGR_BASE_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("AGWMNGR_BASE_URL not configured")
    return base


def _decrypted_token(binding) -> str:
    try:
        return decrypt_data(binding.token_encrypted) if binding.token_encrypted else ""
    except Exception as exc:  # noqa: BLE001 —— 解密失败按缺凭据处理并保留原因
        raise RuntimeError(f"租户凭据解密失败（绑定 {binding.id}）：{exc}") from exc


def invalidate_cache(workspace_id: str | None = None) -> None:
    """绑定写入/轮换后调用；不传则整表失效。"""
    with _CACHE_LOCK:
        if workspace_id is None:
            _CACHE.clear()
        else:
            _CACHE.pop(str(workspace_id), None)


def resolve_connection(workspace_id: str | None) -> TenantConnection:
    """按工作区解析租户连接（绑定唯一来源，无 fallback）。"""
    import time as _time
    if not workspace_id:
        raise RuntimeError(_MISSING_HINT)
    key = str(workspace_id)
    now = _time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit and now - hit[0] < _CACHE_TTL:
            return hit[1]

    from .models import WorkspaceOrchestrationBinding
    binding = (WorkspaceOrchestrationBinding.objects
               .select_related("workspace")
               .filter(workspace_id=key).first())
    if binding is None:
        raise RuntimeError(_MISSING_HINT)
    if not binding.tenant_id or not binding.token_encrypted:
        raise RuntimeError(
            f"工作区 {binding.workspace.slug} 的租户绑定不完整"
            f"（tenant_id/token 缺失）——请检查绑定数据或重跑回填命令")
    conn = TenantConnection(base_url=_base_url(),
                            tenant_id=binding.tenant_id,
                            token=_decrypted_token(binding),
                            application_id=binding.application_id)
    with _CACHE_LOCK:
        _CACHE[key] = (now, conn)
    return conn


def write_binding_token(binding, token: str) -> None:
    """凭据加密落库（创建与轮换共用；明文 token 不落任何日志）。"""
    binding.token_encrypted = encrypt_data(token)
