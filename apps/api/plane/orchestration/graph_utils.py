# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""已发布流程定义的纯图算法。

编译、运行、审批与重跑共用本模块；节点/边形状即 WorkflowVersion.definition，
不访问数据库，也不依赖 Airflow。所有返回集合只含定义中真实存在的节点 key。
"""
from __future__ import annotations


def ancestors(definition: dict, node_key: str) -> set[str]:
    return _traverse(definition, node_key, reverse=True)


def upstream_distances(definition: dict, node_key: str) -> dict[str, int]:
    """上游最短图距离：直接父节点为 1，供输入预算优先保留。"""
    edges = definition.get("edges") or []
    distances = {}
    frontier = {node_key}
    distance = 0
    while frontier:
        distance += 1
        parents = {e.get("source") for e in edges if e.get("target") in frontier}
        parents -= set(distances) | {node_key}
        for parent in parents:
            distances[parent] = distance
        frontier = parents
    return distances


def descendants(definition: dict, node_key: str) -> set[str]:
    return _traverse(definition, node_key, reverse=False)


def _traverse(definition: dict, node_key: str, *, reverse: bool) -> set[str]:
    edges = definition.get("edges") or []
    frontier = {node_key}
    found: set[str] = set()
    while frontier:
        if reverse:
            frontier = {e.get("source") for e in edges if e.get("target") in frontier}
        else:
            frontier = {e.get("target") for e in edges if e.get("source") in frontier}
        frontier -= found | {node_key}
        found |= frontier
    return found


def condition_branch_labels(definition: dict, node_key: str) -> list[str]:
    return [
        str(edge.get("label"))
        for edge in (definition.get("edges") or [])
        if edge.get("source") == node_key and str(edge.get("label") or "").strip()
    ]


def human_choice_target(definition: dict, node_key: str) -> dict | None:
    """人工确认节点直接下游、由审批人选下一步的内部「选择处理方式」节点。

    未配置分支时返回 None；旧版本快照中的系统判断节点仍按原快照处理，不在这里改写。
    """
    targets = {e.get("target") for e in (definition.get("edges") or []) if e.get("source") == node_key}
    return next(
        (n for n in (definition.get("nodes") or [])
         if n.get("key") in targets and n.get("type") == "condition" and n.get("byHuman")),
        None,
    )


def manual_dispatch_source(definition: dict, node_key: str) -> dict | None:
    """新定义直接返回人工源节点；旧冻结快照仍返回其内部选路节点。"""
    source = next((n for n in (definition.get("nodes") or []) if n.get("key") == node_key), None)
    if source and (source.get("dispatch") or {}).get("byHuman"):
        return source
    return human_choice_target(definition, node_key)


def dispatch_source_keys(definition: dict) -> set[str]:
    """新分派源与旧冻结 condition 都参与可达性计算。"""
    return {n.get("key") for n in (definition.get("nodes") or [])
            if n.get("dispatch") or n.get("type") == "condition"}


def pruned_node_keys(definition: dict, choices: dict[str, list[str] | str | None]) -> set[str]:
    """按各条件节点已选 label 集合计算不可达节点。

    未选择/无法解析的选择 fail-open（不剪枝）；普通节点的全部出边均可达。
    任一已选路径仍可达的节点不会被另一分支的选择剪掉。
    """
    nodes = definition.get("nodes") or []
    edges = definition.get("edges") or []
    keys = [n.get("key") for n in nodes]
    if not edges:
        return set()
    dispatch_keys = dispatch_source_keys(definition)
    targets = {e.get("target") for e in edges}
    frontier = [key for key in keys if key not in targets]
    reachable: set[str] = set()
    while frontier:
        current = frontier.pop()
        if current in reachable:
            continue
        reachable.add(current)
        raw = choices.get(current) if current in dispatch_keys else None
        if isinstance(raw, str):
            selected = {raw}
        elif isinstance(raw, (list, tuple, set)):
            selected = {str(v) for v in raw}
        else:
            selected = set()
        valid = set(condition_branch_labels(definition, current))
        if selected and not selected.issubset(valid):
            selected = set()  # 任一无法解析的选择都不猜，保持全可达
        for edge in edges:
            if edge.get("source") != current:
                continue
            label = str(edge.get("label") or "").strip()
            if selected and label not in selected:
                continue
            frontier.append(edge.get("target"))
    return {key for key in keys} - reachable


def nearest_redo_targets(definition: dict, node_key: str, node_types: set[str],
                         *, dispatch_only: bool = False) -> list[dict]:
    """每条上游路径最近的可重做节点；多条路径命中不同目标时全部返回。

    命中目标后不再沿该路径继续向上，避免把近端与共享远端祖先同时作为候选。
    返回顺序按 definition 的拓扑 order，保证 UI 与 API 确定性。
    """
    edges = definition.get("edges") or []
    by_key = {n.get("key"): n for n in (definition.get("nodes") or [])}
    found: set[str] = set()
    has_dispatch = any(n.get("dispatch") or n.get("type") == "condition"
                       for n in (definition.get("nodes") or []))

    def walk(current: str, path: set[str]) -> None:
        parents = [e.get("source") for e in edges if e.get("target") == current]
        for parent in parents:
            if parent in path:  # 定义已校验无环；防御非法历史定义
                continue
            node = by_key.get(parent) or {}
            if node.get("type") in node_types and (
                    not dispatch_only or not has_dispatch
                    or node.get("dispatch") or node.get("type") == "condition"):
                found.add(parent)
            else:
                walk(parent, path | {parent})

    walk(node_key, {node_key})
    return sorted(
        (by_key[key] for key in found),
        key=lambda n: (n.get("order", 0), str(n.get("key") or "")),
    )
