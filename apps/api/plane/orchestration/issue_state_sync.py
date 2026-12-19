# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""控制状态 → 工作项状态打标（等价清单 §6「优化」形态：同库直写）。

寻址按 State.external_id 标签（= 控制状态码，项目模板 DEFAULT_STATES 自带，
用户改名不影响）；**不建任何状态**——状态归用户管理。带标签态被删时回退
组默认，仍无则跳过（状态打标是投影面，失败不阻塞执行）。

负责人规则（§7.3）：等待人工时上牌取人工节点指定审批人（与审批单同源），
缺失回退团队人类成员；agent 上牌见 bot_provisioning（AI 节点 start）。
"""

from plane.db.models.state import State


ACTIVE_NODE_STATES = {"running", "retrying", "waiting_human"}
STATUS_FIELDS = ("issueStateId", "waitingIssueStateId", "failureIssueStateId")


def resolve_issue_state_policy(*, business_status: str, nodes: list[dict], records: list[dict]) -> tuple[str, str | None]:
    """Pure root-card policy: mapped override, default fallback, or transient hold."""
    from .state_machine import TERMINAL_STATUSES
    if business_status in TERMINAL_STATUSES or business_status == "blocked":
        return ("default", None)
    by_key = {node.get("key"): node for node in nodes}
    mapped_active = []
    mapped_failed = []
    business_active = False
    internal_active = False
    for record in records:
        status = record.get("status")
        node = by_key.get(record.get("node_key")) or {}
        if status in ACTIVE_NODE_STATES or status == "failed":
            if status == "failed":
                if any(node.get(field) for field in STATUS_FIELDS):
                    mapped_failed.append((record, node))
                continue
            if node.get("type") == "condition":
                internal_active = True
            else:
                business_active = True
            if any(node.get(field) for field in STATUS_FIELDS):
                mapped_active.append((record, node))
    if len(mapped_active) > 1:
        names = ", ".join(str(node.get("name") or node.get("key")) for _record, node in mapped_active)
        raise ValueError(f"Multiple active work item status writers: {names}")
    if mapped_active:
        record, node = mapped_active[0]
        status = record.get("status")
        target = None
        if status == "waiting_human":
            target = node.get("waitingIssueStateId") or node.get("issueStateId")
        elif status == "failed":
            target = node.get("failureIssueStateId") or node.get("issueStateId")
        else:
            target = node.get("issueStateId")
        if target:
            return ("mapped", str(target))
    if business_active:
        return ("default", None)
    if mapped_failed:
        _record, node = mapped_failed[-1]
        target = node.get("failureIssueStateId") or node.get("issueStateId")
        if target:
            return ("mapped", str(target))
    if internal_active:
        return ("hold", None)
    # Initial queued/running states have no node facts yet; an execution with no
    # activity is still projected by its control state. Terminal was handled above.
    if not records:
        return ("default", None)
    return ("hold", None)


def resolve_issue_state(*, issue, execution):
    """Resolve against immutable execution definition and current node facts."""
    from .execution_context import frozen_definition
    definition = frozen_definition(execution)
    records = list(execution.node_records.values("node_key", "status"))
    action, state_id = resolve_issue_state_policy(
        business_status=execution.business_status,
        nodes=definition.get("nodes") or [], records=records,
    )
    if action == "hold":
        return None
    if action == "default":
        return _target_state(str(issue.project_id), execution.business_status)
    state = State.objects.filter(id=state_id, project_id=issue.project_id).first()
    if state is None:
        raise ValueError(f"Configured work item state is unavailable: {state_id}")
    return state


def _target_state(project_id: str, business_status: str) -> State | None:
    tagged = State.objects.filter(project_id=project_id, external_id=business_status).first()
    if tagged is not None:
        return tagged
    # 边界回退：用户删除了带标签态 → 组默认（模板组语义）
    group = {
        "queued": "backlog", "running": "started", "waiting_human": "started",
        "completed": "completed", "failed": "cancelled", "cancelled": "cancelled",
    }.get(business_status)
    if group is None:
        return None
    return State.objects.filter(project_id=project_id, group=group, default=True).first() or \
        State.objects.filter(project_id=project_id, group=group).order_by("sequence").first()


def sync_issue_state(*, issue, business_status: str, execution=None) -> None:
    """单一工作卡状态投影入口；旧调用无 execution 时保持原默认行为。"""
    state = (resolve_issue_state(issue=issue, execution=execution) if execution is not None
             else _target_state(str(issue.project_id), business_status))
    if state is not None and issue.state_id != state.id:
        issue.state = state
        issue.save(update_fields=["state", "updated_at"])


def approver_user_ids_of(node: dict) -> list[str]:
    """人工节点候选人（definition 快照，去空去重保序）。"""
    raw = node.get("approverUserIds")
    if raw is None:  # 发布迁移前的只读输入；编译输出只使用数组
        legacy = str(node.get("approverUserId") or "").strip()
        raw = [legacy] if legacy else []
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(str(v).strip() for v in raw if str(v or "").strip()))


def approver_user_id_of(node: dict) -> str | None:
    values = approver_user_ids_of(node)
    return values[0] if values else None
