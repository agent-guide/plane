# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""子卡的划分（issue-workflow-status-design §8.2，2026-12-21 定案）。

子工作项代表一条并行分支上的整件活，不代表流程步骤。开了「为此步骤创建子工作项」
的步骤是一张子卡的起点，这张子卡管到这条分支往下的步骤，直到下一个起点或分支汇合。

纯函数，只看定义（编译后的 nodes/edges），不查库：

- ``parallel_regions``：哪些步骤在"几条分支同时跑"的范围里；只有这里的步骤才有子卡；
- ``child_cards``：每张子卡管哪些步骤（``steps``，起点在首位，按拓扑序），
  以及每个步骤归哪张子卡（``owner``）。

汇合点 = 从每条分支的起点都能走到的第一个步骤。汇合之后的步骤归主卡。
嵌套的小分支里没有起点的步骤归外层那张子卡；小分支里有自己的起点时，
它只管到小分支的汇合，汇合之后仍归外层。
分支里起点之前的步骤不属于任何子卡。
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ChildCards:
    # {起点 key: [范围内步骤 key，起点在首位，拓扑序]}
    steps: dict[str, list[str]] = field(default_factory=dict)
    # {步骤 key: 起点 key}，起点指向自己
    owner: dict[str, str] = field(default_factory=dict)
    # 在并行范围里的全部步骤
    regions: frozenset[str] = frozenset()


def _forward(nodes: list[dict], edges: list[dict]) -> tuple[dict[str, list[str]], dict[str, int]]:
    successors: dict[str, list[str]] = {node["key"]: [] for node in nodes}
    for edge in edges:
        target = edge.get("target")
        if target in successors[edge["source"]]:
            continue
        successors[edge["source"]].append(target)
    # 节点在定义里按拓扑序排列（编译器按拓扑序产出）；按下标比较先后。
    order = {node["key"]: index for index, node in enumerate(nodes)}
    return successors, order


def _reachable(start: str, successors: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    queue = [start]
    while queue:
        current = queue.pop()
        for target in successors[current]:
            if target not in seen:
                seen.add(target)
                queue.append(target)
    return seen


def _is_fork(node: dict, successors: dict[str, list[str]]) -> bool:
    """几条分支同时出发：普通多条出边，或可走多条的分派。只走一条的分派是互斥选择。"""
    if len(successors[node["key"]]) < 2:
        return False
    dispatch = node.get("dispatch") or {}
    if dispatch:
        return dispatch.get("mode") == "multiple"
    # 旧冻结快照仍按内部 condition 的 selectionMode 解释。
    return not (node.get("type") == "condition" and node.get("selectionMode") != "multiple")


def parallel_regions(nodes: list[dict], edges: list[dict]) -> list[tuple[frozenset[str], str | None]]:
    """每个并行范围和它的汇合点：(范围内的步骤, 汇合点或 None)。"""
    successors, order = _forward(nodes, edges)
    regions = []
    for node in nodes:
        if not _is_fork(node, successors):
            continue
        heads = successors[node["key"]]
        common = set.intersection(*(_reachable(head, successors) for head in heads))
        join = min(common, key=order.__getitem__) if common else None
        # 从各分支起点往前走，不进入汇合点。
        seen: set[str] = set()
        queue = [head for head in heads if head != join]
        seen.update(queue)
        while queue:
            current = queue.pop()
            for target in successors[current]:
                if target != join and target not in seen:
                    seen.add(target)
                    queue.append(target)
        regions.append((frozenset(seen), join))
    return regions


def child_cards(definition: dict) -> ChildCards:
    """定义里的子卡：每张管哪些步骤。没有起点的流程返回空结果。"""
    nodes = definition.get("nodes") or []
    edges = definition.get("edges") or []
    by_key = {node["key"]: node for node in nodes}
    regions = parallel_regions(nodes, edges)
    in_region = frozenset().union(*(region for region, _join in regions)) if regions else frozenset()
    starts = [node["key"] for node in nodes if node.get("childIssue") and node["key"] in in_region]
    if not starts:
        return ChildCards()
    successors, _order = _forward(nodes, edges)
    owner: dict[str, str] = {}
    for start in starts:
        owner[start] = start
        # 起点所在的最小范围：子卡只管到这个范围的汇合点。
        region, join = min(
            (item for item in regions if start in item[0]), key=lambda item: len(item[0]))
        seen = {start}
        queue = [start]
        while queue:
            current = queue.pop(0)
            for target in successors[current]:
                if target == join or target in seen:
                    continue
                seen.add(target)
                if by_key[target].get("childIssue") and target in in_region:
                    # 另一张子卡从这里开始。它只管到自己所在小分支的汇合，
                    # 汇合之后（如果还在本卡范围内）仍归本卡。
                    inner, inner_join = min(
                        (item for item in regions if target in item[0]), key=lambda item: len(item[0]))
                    if inner_join is not None and inner_join != join and inner_join not in seen:
                        seen.add(inner_join)
                        queue.append(inner_join)
                    continue
                if target not in owner:
                    owner[target] = start
                queue.append(target)
    steps: dict[str, list[str]] = {start: [] for start in starts}
    for node in nodes:
        start = owner.get(node["key"])
        if start is not None:
            steps[start].append(node["key"])
    return ChildCards(steps=steps, owner=owner, regions=in_region)
