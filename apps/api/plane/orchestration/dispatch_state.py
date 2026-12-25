# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""源节点分派状态的唯一读写约定；旧 condition 快照仍按原字段解释。"""

from django.utils import timezone


def dispatch_config(node: dict) -> dict | None:
    return node.get("dispatch") or None


def is_dispatch_node(node: dict) -> bool:
    return bool(dispatch_config(node) or node.get("type") == "condition")


def selection_mode(node: dict) -> str:
    return (dispatch_config(node) or {}).get("mode") or node.get("selectionMode") or "single"


def dispatch_state(result: dict | None) -> dict:
    return dict((result or {}).get("dispatch") or {})


def dispatch_succeeded(node: dict, result: dict | None) -> bool:
    config = dispatch_config(node)
    if config:
        return dispatch_state(result).get("status") == "success"
    return True


def business_completed(result: dict | None) -> bool:
    return bool((result or {}).get("businessCompletedAt"))


def initial_dispatch_state() -> dict:
    return {
        "status": "pending", "attempt": 1, "failureRetries": 0,
        "attempts": [], "chosenBranches": [], "selectionSource": None,
        "startedAt": None, "finishedAt": None, "error": None,
    }


def mark_business_completed(result: dict | None, *, has_dispatch: bool = False) -> dict:
    merged = dict(result or {})
    merged.setdefault("businessCompletedAt", timezone.now().isoformat())
    if has_dispatch:
        merged.setdefault("dispatch", initial_dispatch_state())
    return merged


def choice_map(records) -> dict[str, list[str]]:
    """统一读取新源节点与旧 condition 快照中的有效选择。"""
    choices = {}
    for record in records:
        result = record.result or {}
        chosen = result.get("chosenBranches") or dispatch_state(result).get("chosenBranches")
        if chosen:
            choices[record.node_key] = chosen
    return choices


def record_dispatch_attempt(result: dict | None, *, status: str, chosen: list[str] | None = None,
                            source: str | None = None, error: dict | None = None,
                            advance: bool = False) -> dict:
    """合并分派状态并追加已结束尝试；业务字段原样保留。"""
    merged = dict(result or {})
    current = {**initial_dispatch_state(), **dispatch_state(result)}
    if advance:
        current["attempt"] = int(current.get("attempt") or 1) + 1
        current["failureRetries"] = 0
        current["chosenBranches"] = []
        current["selectionSource"] = None
        current["startedAt"] = None
        current["finishedAt"] = None
    now = timezone.now().isoformat()
    current["status"] = status
    if status == "running":
        current["startedAt"] = now
        current["finishedAt"] = None
    if status in ("running", "success"):
        current["error"] = None
    if chosen is not None:
        current["chosenBranches"] = chosen
    if source is not None:
        current["selectionSource"] = source
    if error is not None:
        current["error"] = error
    if status in ("success", "failed", "waiting_human"):
        current["finishedAt"] = now
    if status in ("success", "failed", "waiting_human"):
        current["attempts"] = list(current.get("attempts") or []) + [{
            "attempt": current["attempt"], "status": status,
            "chosenBranches": list(current.get("chosenBranches") or []),
            "selectionSource": current.get("selectionSource"),
            "error": current.get("error"),
            "startedAt": current.get("startedAt"), "finishedAt": now,
        }]
    merged["dispatch"] = current
    return merged
