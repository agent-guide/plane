# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""驳回动作建议（只提供默认建议，不代替用户确认）。"""

_CONTENT_WORDS = ("金额", "内容", "重新生成", "修改")
_ROUTE_WORDS = ("分派", "分支", "路径", "路线", "流向", "route", "branch", "dispatch")


def suggest_redo_action(reason: str | None) -> str | None:
    """只在文案足够明确时给建议；模糊表述返回 None，不猜。"""
    text = (reason or "").strip().lower()
    if not text:
        return None
    if any(word in text for word in _ROUTE_WORDS):
        return "redispatch"
    if any(word in text for word in _CONTENT_WORDS):
        return "redo_content"
    return None
