# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""驳回落点：把工作退回给上游哪一步。

驳回是把这张确认单所依据的工作退回给上游某一步的负责人。可以退回的范围是被驳回
节点上游全部真实业务步骤（数字员工、工具、人工），默认退给最近的一步；多条路径
各有最近目标时由人选择。内部 condition 只服务旧冻结快照，不进入可选范围。
"""
from __future__ import annotations

from .graph_utils import descendants, human_choice_target, nearest_redo_targets, upstream_distances

BUSINESS_TYPES = {"human_approval", "ai", "tool"}
REDO_ACTIONS = ("redo_content", "redispatch")


def started_step_keys(execution) -> set[str]:
    """已经开始过的步骤：退回更早的步骤时，这些步骤的工作会被重做。"""
    from .node_runtime import NodeRuntimeRecord
    return set(execution.node_records.exclude(
        status__in=(NodeRuntimeRecord.Status.PENDING, NodeRuntimeRecord.Status.SKIPPED,
                    NodeRuntimeRecord.Status.CANCELLED)).values_list("node_key", flat=True))


def decides_next_step(definition: dict, node: dict) -> bool:
    """这一步是否负责决定下一步（配置了分派，或旧快照里紧随其后的内部选路）。"""
    return bool(node.get("dispatch") or node.get("type") == "condition"
                or human_choice_target(definition, node.get("key")))


def redo_options(definition: dict, node_key: str, *, started: set[str] | None = None,
                 types: set[str] | None = None) -> list[dict]:
    """被驳回节点上游全部可退回的业务步骤，由近到远。

    只列已经开始过的步骤：分支没走到、被人跳过的步骤没有做过工作，无从退回。
    每项是定义里的节点，另带 distance（到被驳回节点的最短步数）、
    canRedispatch（是否负责决定下一步）、rerunCount（选它之后要重做的步骤数）。
    """
    types = BUSINESS_TYPES if types is None else types
    by_key = {n.get("key"): n for n in (definition.get("nodes") or [])}
    options = []
    for key, distance in upstream_distances(definition, node_key).items():
        node = by_key.get(key) or {}
        if node.get("type") not in types or (started is not None and key not in started):
            continue
        options.append({
            **node, "distance": distance, "canRedispatch": decides_next_step(definition, node),
            "rerunCount": len({key} | (descendants(definition, key) & (started or set()))),
        })
    return sorted(options, key=lambda n: (n["distance"], n.get("order", 0)))


def nearest_options(options: list[dict]) -> list[dict]:
    """离被驳回节点最近的那一层候选。"""
    if not options:
        return []
    nearest = min(node["distance"] for node in options)
    return [node for node in options if node["distance"] == nearest]


def nearest_for_action(definition: dict, node_key: str, action: str, types: set[str] | None = None,
                        started: set[str] | None = None) -> list[dict]:
    """未指定目标时的默认候选：重做取最近的业务步骤，重派取最近负责决定下一步的步骤。

    与可选范围同一口径：只看已经开始过的步骤（传了执行情况时）。
    """
    if action == "redispatch":
        capable = [node for node in redo_options(definition, node_key, started=started) if node["canRedispatch"]]
        if capable:
            return nearest_options(capable)
        # 只有旧冻结快照的内部选路步骤才算数：流程里没有任何步骤负责决定下一步时，
        # 重派没有对象（不能退回到「最近的一步」上去）。
        return [
            node for node in nearest_redo_targets(
                definition, node_key, BUSINESS_TYPES | {"condition"}, dispatch_only=True)
            if node.get("type") == "condition"]
    return nearest_options(redo_options(definition, node_key, started=started, types=types))


def resolve_redo_target(*, definition: dict, node_key: str, action: str,
                       requested: str | None = None, started: set[str] | None = None,
                       types: set[str] | None = None):
    """驳回退给谁。返回 (目标节点, 可选范围, 原因)。

    目标为 None 时原因取：no_upstream（没有可退回的上游）、target_required
    （未指定且最近的候选不止一个，或指定的不是可退回的步骤）、not_dispatchable
    （指定的步骤不负责决定下一步，不能重派）。
    """
    if action not in REDO_ACTIONS:
        raise ValueError(f"Unknown redo action: {action}")
    options = redo_options(definition, node_key, started=started, types=types)
    requested_key = str(requested or "")
    if requested_key:
        target = next((n for n in options if n.get("key") == requested_key), None)
        if target is None and action == "redispatch":
            # 旧冻结快照的内部选路步骤：旧客户端仍可直接指定。
            upstream = upstream_distances(definition, node_key)
            legacy = next((n for n in (definition.get("nodes") or [])
                           if n.get("key") == requested_key), {})
            if legacy.get("type") == "condition" and requested_key in upstream:
                target = legacy
        if target is None:
            return None, options, "target_required"
        if action == "redispatch":
            if not decides_next_step(definition, target):
                return None, options, "not_dispatchable"
            if not (target.get("dispatch") or target.get("type") == "condition"):
                target = human_choice_target(definition, target["key"]) or target
        return target, options, None
    nearest = nearest_for_action(definition, node_key, action, types, started)
    if len(nearest) == 1:
        return nearest[0], options, None
    return None, options, ("target_required" if nearest else "no_upstream")
