# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""画布 graph → 可执行 definition 编译器（自 experts-backend workflow_graph_compiler
+ domain/workflow_graph 移植，阶段 2′ 流程编辑前置）。

- 画布 graph（编辑态）：{version, nodes:[{id,type,position,data}], edges:[{source,target,label}]}
  ——position 是纯视图数据，绝不进执行路径
- definition（执行契约）：{nodes:[{key,type,name,order,...camelCase 业务字段}],
  edges:[{source,target,label}]}——存 WorkflowVersion.definition，DAG 生成器吃这个形状
- 编译有意有损：position/未知 data 键丢弃——画布上挪节点不改变 definition 哈希，
  不触发等值流程的重发布（与旧实现同一语义）
- 错误码沿用旧链（WORKFLOW_EMPTY/WORKFLOW_CYCLE/...），画布保存失败提示同一套
"""

import re

from .services import TeamDomainError

# 画布节点类型（编辑器发射的历史命名；"agent" 即 AI 节点）
NODE_TYPE_AGENT = "agent"
NODE_TYPE_TOOL = "tool"
NODE_TYPE_CONDITION = "condition"
NODE_TYPE_HUMAN_CONFIRM = "human_confirm"

# 画布类型 → definition 类型
_CANVAS_TO_DEFINITION = {
    NODE_TYPE_AGENT: "ai",
    NODE_TYPE_TOOL: "tool",
    NODE_TYPE_CONDITION: "condition",
    NODE_TYPE_HUMAN_CONFIRM: "human_approval",
}

_UNSAFE_KEY_CHARS = re.compile(r"[^a-zA-Z0-9_-]+")


def compile_graph(graph: dict, *, internal_router_id: str | None = None) -> dict:
    """画布 graph 编译为校验过的 definition；非法输入抛 TeamDomainError(400)。"""
    if not isinstance(graph, dict):
        raise TeamDomainError("workflow_graph_invalid", "Workflow graph must be an object")
    nodes = graph.get("nodes") or []
    if any(n.get("type") == NODE_TYPE_CONDITION for n in nodes):
        raise TeamDomainError(
            "workflow_node_type_unknown",
            "Condition nodes are internal; configure dispatch on outgoing edges",
        )
    edges = graph.get("edges") or []
    node_ids = {n.get("id") for n in nodes}
    # 悬挂边（指向已删节点）直接丢弃——画布删除可能留尾巴，后端不信任客户端形状
    edges = [e for e in edges if e.get("source") in node_ids and e.get("target") in node_ids]
    # 同一对节点只允许一种语义；完全重复的 UI 边规范化为一条执行依赖。
    by_pair = {}
    for edge in edges:
        pair = (edge.get("source"), edge.get("target"))
        semantics = {k: v for k, v in edge.items()
                     if k not in ("id", "source", "target")
                     and v is not None and not (k in ("label", "description") and not str(v).strip())}
        if pair in by_pair and by_pair[pair] != semantics:
            raise TeamDomainError(
                "workflow_graph_invalid",
                f"Duplicate edge '{pair[0]}'->'{pair[1]}' has conflicting configuration",
            )
        by_pair[pair] = semantics
    deduplicated = []
    seen_pairs = set()
    for edge in edges:
        pair = (edge.get("source"), edge.get("target"))
        if pair not in seen_pairs:
            deduplicated.append(edge)
            seen_pairs.add(pair)
    edges = deduplicated

    if not nodes:
        raise TeamDomainError("workflow_empty", "A workflow needs at least one node")

    dispatch_configs = _dispatch_configs(nodes, edges, internal_router_id=internal_router_id)
    _validate_connected(nodes, edges)
    ordered = _topological_order(nodes, edges)
    keys = _node_keys(ordered)
    compiled = [_compile_node(node, keys[node["id"]], order, dispatch_configs.get(node["id"]))
                for order, node in enumerate(ordered)]
    compiled_edges = [
        {k: v for k, v in {
            "source": keys[e["source"]], "target": keys[e["target"]], "label": e.get("label"),
            "description": _text(e.get("description")),
        }.items() if v is not None}
        for e in edges
    ]
    # 子工作项只在并行分支上提供（状态专项设计 §8.2）：步骤不再并行时开关不生效。
    _drop_child_issue_outside_branches(compiled, compiled_edges)
    _validate_dispatch_branches(compiled, compiled_edges)
    _validate_edge_labels(compiled, compiled_edges)
    _validate_status_writers(compiled, compiled_edges)
    return {"nodes": compiled, "edges": compiled_edges}


def _validate_connected(nodes: list, edges: list) -> None:
    """除单节点流程外禁止孤岛；执行顺序只能由显式连线表达。"""
    if len(nodes) <= 1:
        return
    adjacency = {n.get("id"): set() for n in nodes}
    for edge in edges:
        source, target = edge.get("source"), edge.get("target")
        adjacency[source].add(target)
        adjacency[target].add(source)
    first = nodes[0].get("id")
    reached, frontier = set(), [first]
    while frontier:
        current = frontier.pop()
        if current in reached:
            continue
        reached.add(current)
        frontier.extend(adjacency[current] - reached)
    if len(reached) != len(nodes):
        names = [str((n.get("data") or {}).get("name") or n.get("id"))
                 for n in nodes if n.get("id") not in reached]
        raise TeamDomainError(
            "workflow_graph_invalid",
            "Workflow has disconnected nodes: " + ", ".join(names))


def _dispatch_configs(nodes: list, edges: list, *, internal_router_id: str | None = None) -> dict[str, dict]:
    """把同一源节点的出边分派配置规范化到源节点，不生成内部执行节点。"""
    configs: dict[str, dict] = {}
    for node in nodes:
        outgoing = [e for e in edges if e.get("source") == node.get("id")]
        config = next((e.get("dispatch") for e in outgoing if e.get("dispatch") is not None), None)
        if config is None:
            continue
        if any(e.get("dispatch") != config for e in outgoing):
            raise TeamDomainError("workflow_graph_invalid", "Outgoing dispatch settings must match")
        if not isinstance(config, dict):
            raise TeamDomainError("workflow_graph_invalid", "dispatch must be an object")
        mode = str(config.get("mode") or "single")
        if mode not in ("single", "multiple"):
            raise TeamDomainError("workflow_graph_invalid", "dispatch.mode must be single or multiple")
        if not outgoing:
            raise TeamDomainError("workflow_graph_invalid", "dispatch requires outgoing edges")
        is_human_step = node.get("type") == NODE_TYPE_HUMAN_CONFIRM
        if config.get("byHuman") and not is_human_step:
            raise TeamDomainError(
                "workflow_graph_invalid",
                f"Only human confirmation steps may let the approver choose the next step: '{node.get('id')}'")
        try:
            approvers = (None if is_human_step else _approver_user_ids(
                {"approverUserIds": config.get("approverUserIds")}))
        except ValueError as exc:
            raise TeamDomainError("workflow_graph_invalid", str(exc))
        if not is_human_step and not approvers:
            raise TeamDomainError(
                "workflow_approver_unavailable",
                f"Step '{(node.get('data') or {}).get('name') or node.get('id')}' needs someone to choose "
                "the next step when automatic routing fails")
        configs[node["id"]] = {
            "mode": mode,
            "byHuman": is_human_step,
            **({} if is_human_step else {
                "prompt": _text(config.get("prompt")),
                "expertId": _text(config.get("expertId")) or internal_router_id,
                "internalRouter": not bool(config.get("expertId")),
                "approverUserIds": approvers,
            }),
        }
    return configs


def _topological_order(nodes: list, edges: list) -> list:
    """Kahn 拓扑排序：就绪节点按声明顺序取——单链流程保持作者键入的顺序。"""
    indegree = {n["id"]: 0 for n in nodes}
    successors: dict[str, list[str]] = {n["id"]: [] for n in nodes}
    for edge in edges:
        source, target = edge.get("source"), edge.get("target")
        if source == target:
            raise TeamDomainError("workflow_cycle", f"Workflow graph is not a DAG: self loop on node {source}")
        if source not in successors or target not in indegree:
            raise TeamDomainError("workflow_cycle", f"Workflow graph is not a DAG: edge {source}->{target} references an unknown node")
        successors[source].append(target)
        indegree[target] += 1

    ordered: list[str] = []
    ready = [node_id for node_id, degree in indegree.items() if degree == 0]
    while ready:
        node_id = ready.pop(0)
        ordered.append(node_id)
        for successor in successors[node_id]:
            indegree[successor] -= 1
            if indegree[successor] == 0:
                ready.append(successor)
    if len(ordered) != len(indegree):
        raise TeamDomainError("workflow_cycle", "Workflow graph is not a DAG: graph contains a cycle")
    by_id = {n["id"]: n for n in nodes}
    return [by_id[node_id] for node_id in ordered]


def _node_keys(ordered: list) -> dict[str, str]:
    """画布 id → 稳定且 DAG 安全的节点 key（作 Airflow task id，字符集受限）。"""
    keys: dict[str, str] = {}
    for index, node in enumerate(ordered):
        slug = _UNSAFE_KEY_CHARS.sub("_", str(node.get("id") or "")).strip("_") or "node"
        keys[node["id"]] = f"{slug}_{index}"
    return keys


def _compile_node(node: dict, key: str, order: int, dispatch: dict | None = None) -> dict:
    node_type = _CANVAS_TO_DEFINITION.get(node.get("type"))
    if node_type is None:
        raise TeamDomainError("workflow_node_type_unknown", f"Unknown canvas node type '{node.get('type')}'")

    data = node.get("data") or {}
    name = str(data.get("name") or "").strip() or key
    compiled = {
        "key": key, "type": node_type, "name": name, "order": order,
        "timeoutSeconds": _optional_int(data.get("timeoutSeconds")),
        "retries": _optional_int(data.get("retries")),
    }
    try:
        if node_type == "ai":
            compiled["expertId"] = _text(data.get("expertId"))
            compiled["prompt"] = _text(data.get("prompt"))
            # 连接绑定（连接管理设计 §6）：仅连接名进 definition，凭据永不入
            conn_map = data.get("connections")
            if isinstance(conn_map, dict) and conn_map:
                compiled["connections"] = {
                    str(k): str(v) for k, v in conn_map.items() if str(v or "").strip()
                }
        elif node_type == "tool":
            compiled["toolName"] = _text(data.get("toolName") or data.get("tool_name"))
            compiled["connection"] = _text(data.get("connection"))
            compiled["params"] = data.get("params") or None
        else:  # human_approval
            compiled["approverUserIds"] = _approver_user_ids(data)
            compiled["escalationUserId"] = _text(data.get("escalationUserId"))
            compiled["prompt"] = _text(data.get("prompt"))
            compiled["message"] = _text(data.get("message"))
            # 终态人工节点只有说明/附件与固定批准/驳回。旧草稿中的
            # options/freeText 不进入新发布定义；旧执行仍读原发布快照。
        if node_type != "condition":
            # 可选的工作卡状态映射。未配置时不改变定义哈希和默认状态行为；
            # 内部 condition 永远只记录过程，不能移动工作卡栏目。
            for field in ("issueStateId", "waitingIssueStateId", "failureIssueStateId"):
                value = _text(data.get(field))
                if value:
                    compiled[field] = value
            if node_type == "human_approval":
                # 人工步骤进入即等待确认。新发布只保留等待状态；旧冻结定义不改写。
                legacy_enter = compiled.pop("issueStateId", None)
                if legacy_enter and not compiled.get("waitingIssueStateId"):
                    compiled["waitingIssueStateId"] = legacy_enter
        if dispatch:
            compiled["dispatch"] = {k: v for k, v in dispatch.items() if v is not None}
    except ValueError as exc:
        raise TeamDomainError("workflow_node_invalid", str(exc))

    # 范围校验（对齐旧 pydantic gt=0 / ge=0）：越界值报可定位错误而非静默吞掉
    timeout = compiled.get("timeoutSeconds")
    if timeout is not None and timeout <= 0:
        raise TeamDomainError("workflow_node_invalid", "timeoutSeconds must be > 0")
    retries = compiled.get("retries")
    if retries is not None and retries < 0:
        raise TeamDomainError("workflow_node_invalid", "retries must be >= 0")

    # 手工启动动作（状态专项设计 §10）：给用户看的动作名称，以及谁可以启动。
    # 未配置时不进入定义，保持既有哈希；角色只认 admin / member。
    action_name = _text(data.get("actionName"))
    action_roles = data.get("actionRoles")
    if action_name or action_roles:
        roles = [str(role) for role in (action_roles or []) if str(role) in ("admin", "member")]
        unknown = [str(role) for role in (action_roles or []) if str(role) not in ("admin", "member")]
        if unknown or (action_roles and not roles):
            raise TeamDomainError("workflow_node_invalid", f"Step '{name}' has an unknown action role")
        compiled["action"] = {
            **({"name": action_name} if action_name else {}),
            **({"roles": roles} if roles else {}),
        }

    # 执行绑定子卡（状态专项设计 §8.2）：从该步骤起创建一张真实的子工作项，
    # 覆盖这条并行分支往下的步骤，状态字段这时作用于子卡而不是主卡。
    if data.get("childIssue"):
        if node_type not in ("ai", "human_approval"):
            raise TeamDomainError(
                "workflow_node_invalid", f"Step '{name}' cannot create a child work item: only agent and human steps can")
        compiled["childIssue"] = True

    # None 值键剔除——保持与旧「未设置不入序列化」的规范形一致，等值定义哈希稳定
    return {k: v for k, v in compiled.items() if v is not None}


def _validate_dispatch_branches(nodes: list, edges: list) -> None:
    """分派源的出边必须有唯一名称；自动分派必须有可验证的判断员工。"""
    dispatch_keys = {n["key"] for n in nodes if n.get("dispatch")}
    if not dispatch_keys:
        return
    outgoing: dict[str, list[str | None]] = {key: [] for key in dispatch_keys}
    for edge in edges:
        if edge["source"] in dispatch_keys:
            outgoing[edge["source"]].append(edge.get("label"))
    for key, labels in outgoing.items():
        if len(labels) < 2:
            raise TeamDomainError("workflow_graph_invalid", f"Dispatch node '{key}' requires at least two outgoing branches")
        if any(not str(label or "").strip() for label in labels):
            raise TeamDomainError("workflow_graph_invalid", f"Dispatch node '{key}' has an unlabelled branch")
        if len({str(label).strip() for label in labels}) != len(labels):
            raise TeamDomainError("workflow_graph_invalid", f"Dispatch node '{key}' has duplicate branch labels")
    for node in nodes:
        dispatch = node.get("dispatch") or {}
        if (dispatch and not dispatch.get("byHuman")
                and not dispatch.get("expertId") and not dispatch.get("internalRouter")):
            raise TeamDomainError("workflow_node_invalid", f"Dispatch node '{node['key']}' requires an agent")


def _drop_child_issue_outside_branches(nodes: list, edges: list) -> None:
    """串行步骤和汇合节点没有子工作项：留在定义里的开关在这里摘掉。"""
    from .child_scopes import parallel_regions
    nodes = sorted(nodes, key=lambda node: node["order"])
    regions = parallel_regions(nodes, edges)
    in_branch = {key for region, _join in regions for key in region}
    for node in nodes:
        if node.get("childIssue") and node["key"] not in in_branch:
            del node["childIssue"]


def _validate_status_writers(nodes: list, edges: list) -> None:
    """Only statically exclusive/ordered nodes may write the root Issue State.

    几条分支同时跑的范围里，设了看板状态的步骤必须属于一张子工作项（状态专项
    设计 §5、§8.2）：主卡同时只能在一列。冲突步骤一次列全。
    """
    fields = ("issueStateId", "waitingIssueStateId", "failureIssueStateId")
    from .child_scopes import child_cards
    cards = child_cards({"nodes": nodes, "edges": edges})
    # 子卡名下的步骤写的是子卡，不参与主卡写者互斥。
    writers = [n for n in nodes if n["key"] not in cards.owner and any(n.get(field) for field in fields)]
    names = {n["key"]: str(n.get("name") or n["key"]) for n in writers}
    loose = sorted((n["key"] for n in writers if n["key"] in cards.regions), key=names.__getitem__)
    if loose:
        raise TeamDomainError(
            "workflow_graph_invalid",
            "Steps that run in parallel need a child work item before they may set the work item status: "
            + ", ".join(names[key] for key in loose),
        )
    if len(writers) < 2:
        return
    outgoing = {n["key"]: [] for n in nodes}
    ancestors = {n["key"]: set() for n in nodes}
    for edge in edges:
        outgoing[edge["source"]].append(edge["target"])
    for node in sorted(nodes, key=lambda n: n["order"]):
        for target in outgoing[node["key"]]:
            ancestors[target].update(ancestors[node["key"]] | {node["key"]})

    # Each path remembers single-choice condition branches. A conflict on any
    # shared choice proves exclusivity, including nested XOR branches.
    paths = {n["key"]: [{}] for n in nodes}
    for node in sorted(nodes, key=lambda n: n["order"]):
        source = node["key"]
        for edge in (e for e in edges if e["source"] == source):
            branch_paths = []
            for path in paths[source]:
                branch = dict(path)
                if node.get("dispatch") and node["dispatch"].get("mode") != "multiple":
                    branch[source] = edge["target"]
                branch_paths.append(branch)
            target = edge["target"]
            for path in branch_paths:
                if path not in paths[target]:
                    paths[target].append(path)
            if len(paths[target]) > 128:
                raise TeamDomainError(
                    "workflow_graph_invalid",
                    "Too many status routing paths; simplify exclusive branches before publishing",
                )

    clashing: set[str] = set()
    for index, left in enumerate(writers):
        for right in writers[index + 1:]:
            a, b = left["key"], right["key"]
            if a in ancestors[b] or b in ancestors[a]:
                continue
            exclusive = any(
                pa.get(key) != pb.get(key)
                for pa in paths[a] for pb in paths[b]
                for key in pa.keys() & pb.keys()
            )
            if not exclusive:
                clashing.update((a, b))
    if clashing:
        raise TeamDomainError(
            "workflow_graph_invalid",
            "Only one step of a sequential flow may set the work item status at a time; these may run in "
            "parallel: " + ", ".join(names[key] for key in sorted(clashing, key=names.__getitem__)),
        )


def _validate_edge_labels(nodes: list, edges: list) -> None:
    dispatch_keys = {n["key"] for n in nodes if n.get("dispatch")}
    for edge in edges:
        if edge["source"] not in dispatch_keys and str(edge.get("label") or "").strip():
            raise TeamDomainError(
                "workflow_graph_invalid",
                f"Only dispatch nodes may label outgoing edges: '{edge['source']}'")


def _text(value) -> str | None:
    text = str(value).strip() if value is not None else ""
    return text or None


def _approver_user_ids(data: dict) -> list[str] | None:
    """候选人规范形：去空、去重、保序；空列表与不设置都不入定义。"""
    raw = data.get("approverUserIds")
    if raw is None:
        legacy = _text(data.get("approverUserId"))
        raw = [legacy] if legacy else []
    if not isinstance(raw, list):
        raise ValueError("approverUserIds must be an array")
    values = list(dict.fromkeys(filter(None, (_text(v) for v in raw))))
    return values or None


def _optional_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
