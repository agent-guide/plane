# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""统一错误信封构造（错误面设计 §3.2/§3.3）。

所有面向 API 的错误响应（编排域与 plane core）共用本构造器——码/动作/可重试
查注册表，error_id 供报障定位（同请求内日志可按 ID 检索）。禁止手搓 dict 信封。
"""

from __future__ import annotations

import logging
import uuid

from .registry import spec

logger = logging.getLogger("plane.errors")


def error_payload(code: str, message: str | None = None) -> dict:
    """统一信封：{code, error, userAction, retryable, errorId}。

    message 缺省取注册表英文排障默认文本；errorId 每次响应新生成（短 ID，
    随日志落库，用户报障报此编号运维可直达）。
    """
    s = spec(code)  # 未注册码 → KeyError（fail-loud）
    error_id = uuid.uuid4().hex[:12]
    logger.warning("api_error_rejected code=%s error_id=%s", code, error_id)
    return {
        "code": code,
        "error": message if message is not None else s.detail,
        "userAction": s.user_action,
        "retryable": s.retryable,
        "errorId": error_id,
    }
