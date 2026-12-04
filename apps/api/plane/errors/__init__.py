# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""错误面共享层：全系统错误码注册表（单一事实源）。

plane core（app/api views）与编排域（orchestration）共用——core 的
EXECUTION_STATE_LOCKED 与编排域码同表，禁止任何一侧长出第二套注册处。
"""

from .registry import (  # noqa: F401
    REGISTRY,
    RUNTIME_ERROR_CODES,
    ErrorSpec,
    i18n_key,
    spec,
    user_visible_codes,
)
from .payload import error_payload  # noqa: F401


class CodedError(RuntimeError):
    """非 HTTP、非 agent-turn 路径的带码基础设施错误（错误面设计 A.4 收敛）。

    禁止裸 `raise RuntimeError(<免费文本>)`——基础设施错误（引擎未配置、连接
    缺失、内部端点拒绝、网关拒绝）一律带注册码抛出，归一化时码直达。
    """

    def __init__(self, code: str, message: str | None = None):
        s = spec(code)  # 未注册码 → KeyError（fail-loud）
        super().__init__(message if message is not None else s.detail)
        self.code = code
