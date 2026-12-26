# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""控制状态 → 工作项状态打标（等价清单 §6「优化」形态：同库直写）。

寻址按 State.external_id 标签（= 控制状态码，项目模板 DEFAULT_STATES 自带，
用户改名不影响）；**不建任何状态**——状态归用户管理。带标签态被删时回退
组默认，仍无则跳过（状态打标是投影面，失败不阻塞执行）。

负责人规则（§7.3）：等待人工时上牌取人工节点指定审批人（与审批单同源），
缺失回退团队人类成员；agent 上牌见 bot_provisioning（AI 节点 start）。
"""

from plane.db.models.state import EXTERNAL_STATE_SOURCE, State


ACTIVE_NODE_STATES = {"running", "retrying", "waiting_human"}
STATUS_FIELDS = ("issueStateId", "waitingIssueStateId", "failureIssueStateId")


def resolve_issue_state_policy(
    *, business_status: str, nodes: list[dict], records: list[dict], edges: list[dict] | None = None,
) -> tuple[str, str | None]:
    """Pure root-card policy: mapped override, default fallback, or transient hold.

    ``edges`` 给出时按子卡范围判断哪些步骤写的是子卡而不是主卡；只传节点时
    沿用旧的"只有起点自己"口径（直接调用方与历史测试）。
    """
    from .child_scopes import child_cards
    from .state_machine import TERMINAL_STATUSES
    if business_status in TERMINAL_STATUSES or business_status == "blocked":
        return ("default", None)
    by_key = {node.get("key"): node for node in nodes}
    cards = child_cards({"nodes": nodes, "edges": edges or []}).owner if edges else {}
    mapped_active = []
    mapped_failed = []
    business_active = False
    internal_active = False
    child_active = False
    for record in records:
        status = record.get("status")
        node = by_key.get(record.get("node_key")) or {}
        if record.get("node_key") in cards or node.get("childIssue"):
            # 执行绑定子卡节点只写自己的子卡，不替主卡选状态；但只要它还在跑，
            # 主卡就按整体执行状态显示（执行中 / 等待确认），而不是停在原处（§8.2）。
            if status in ACTIVE_NODE_STATES:
                child_active = True
            continue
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
    if internal_active and not child_active:
        return ("hold", None)
    if child_active:
        return ("default", None)
    # Initial queued/running states have no node facts yet; an execution with no
    # activity is still projected by its control state. Terminal was handled above.
    if not records:
        return ("default", None)
    return ("hold", None)


def resolve_issue_state(*, issue, execution) -> State | None:
    """Resolve against immutable execution definition and current node facts."""
    state, _detail = resolve_issue_state_with_reason(issue=issue, execution=execution)
    return state


def resolve_issue_state_with_reason(*, issue, execution) -> tuple[State | None, dict]:
    """The target State plus why it applies, so every change can be audited."""
    from .execution_context import frozen_definition
    definition = frozen_definition(execution)
    records = list(execution.node_records.values("node_key", "status"))
    nodes = definition.get("nodes") or []
    action, state_id = resolve_issue_state_policy(
        business_status=execution.business_status, nodes=nodes, records=records,
        edges=definition.get("edges") or [],
    )
    if action == "hold":
        return None, {}
    if action == "default":
        return _target_state(str(issue.project_id), execution.business_status), {
            "rule": "default", "cause": execution.business_status,
        }
    state = State.objects.filter(id=state_id, project_id=issue.project_id, archived_at__isnull=True).first()
    if state is None:
        raise ValueError(f"Configured work item state is unavailable: {state_id}")
    mapped = next((record for record in records if _mapped_target(
        next((node for node in nodes if node.get("key") == record.get("node_key")), {}), record.get("status")) == state_id), None)
    return state, {
        "rule": "mapped",
        "node_key": str((mapped or {}).get("node_key") or ""),
        "cause": str((mapped or {}).get("status") or ""),
    }


# 子卡跟当前步骤：步骤状态直接决定子卡在哪个阶段。
CHILD_NODE_STATE_ROLES = {
    "running": "running", "retrying": "running", "pending": "queued",
    "waiting_human": "waiting_human", "success": "completed", "failed": "failed",
    "cancelled": "cancelled", "skipped": "cancelled",
}


CHILD_ACTIVE_STATUSES = ("running", "retrying", "waiting_human", "failed")
CHILD_SETTLED_STATUSES = ("success", "skipped", "cancelled")


def resolve_child_state(
    *, steps: list[dict], statuses: dict[str, str], execution_status: str, project_id: str,
    dispatch_skipped: set[str] | None = None,
) -> State | None:
    """子卡的目标状态，None 表示不改（issue-workflow-status-design §8.2）。

    跟范围内正在执行或刚结束的那个步骤：用它自己的看板状态设置；进行中的步骤
    没设置时不改状态，等待和失败一定显示；整张子卡都没设置过时按范围整体显示。范围内的步骤全部完成，子卡才完成。
    """
    from .state_machine import TERMINAL_STATUSES
    started = [(node, statuses[node["key"]]) for node in steps
               if statuses.get(node["key"], "pending") != "pending"]
    if not started:
        return None
    active = [(node, status) for node, status in started if status in CHILD_ACTIVE_STATUSES]
    node, status = active[0] if active else started[-1]
    mapped = (_mapped_target(node, status) if status in CHILD_ACTIVE_STATUSES else None)
    if mapped:
        state = State.objects.filter(id=mapped, project_id=project_id, archived_at__isnull=True).first()
        if state is not None:
            return state
    # 等待和失败一定要看得见：步骤没设置时用项目默认的等待 / 失败状态。
    if status in ("waiting_human", "failed"):
        return _target_state(project_id, CHILD_NODE_STATE_ROLES[status])
    all_settled = all(statuses.get(step["key"], "pending") in ("success", "skipped") for step in steps)
    if any(statuses.get(key) == "skipped" for key in (dispatch_skipped or set())):
        # 未选中事实覆盖整张子卡；后续步骤可能从未创建记录，不能因缺记录回到 running。
        return _target_state(project_id, "cancelled")
    if all_settled:
        return _target_state(project_id, "completed")
    # 执行整体结束时，没收口的子卡跟随整体的终态（取消的执行不留下执行中的子卡）。
    if status == "cancelled":
        return _target_state(project_id, "cancelled")
    if execution_status in CHILD_NODE_STATE_ROLES and execution_status in TERMINAL_STATUSES:
        return _target_state(project_id, execution_status)
    if status in ("success", "skipped"):
        # 范围内还有 pending 步骤时只是步骤间交接，绝不能按单步 success 提前完成子卡。
        if any(step.get("issueStateId") for step in steps):
            return None
        return _target_state(project_id, "running")
    if any(step.get("issueStateId") for step in steps):
        return None  # 某步骤配置过执行中状态，当前步骤没配置时保持原位；仅等待/失败配置不参与保持。
    return _target_state(project_id, CHILD_NODE_STATE_ROLES[status])


def _mapped_target(node: dict, status: str | None) -> str | None:
    if not status or not any(node.get(field) for field in STATUS_FIELDS):
        return None
    if status == "waiting_human":
        return node.get("waitingIssueStateId") or node.get("issueStateId")
    if status == "failed":
        return node.get("failureIssueStateId") or node.get("issueStateId")
    return node.get("issueStateId") if status in ACTIVE_NODE_STATES else None


# The control statuses a workflow can reach and project onto a card. "blocked" is
# reserved by the state machine and never assigned today, so it is not required.
REQUIRED_STATE_ROLES = ("queued", "running", "waiting_human", "completed", "failed", "cancelled")


def missing_state_roles(project_id) -> list[str]:
    """Roles a project already uses but has no Status for.

    A project that never adopted runtime roles keeps its legacy group-default
    behaviour. Once it has any role tag, a missing one is a real gap: it means a
    role was lost, and guessing another Status would silently misplace cards.
    """
    tagged = set(State.objects.filter(
        project_id=project_id, external_source=EXTERNAL_STATE_SOURCE, archived_at__isnull=True, deleted_at__isnull=True,
    ).exclude(external_id__isnull=True).exclude(external_id="").values_list("external_id", flat=True))
    if not tagged:
        return []
    return [role for role in REQUIRED_STATE_ROLES if role not in tagged]


def _target_state(project_id: str, business_status: str) -> State | None:
    tagged = State.objects.filter(project_id=project_id, external_id=business_status, archived_at__isnull=True).first()
    if tagged is not None:
        return tagged
    if business_status in REQUIRED_STATE_ROLES and business_status in missing_state_roles(project_id):
        # Fail closed: the project relies on role tags and this one is gone.
        raise ValueError(f"Work item status role is not assigned in this project: {business_status}")
    # Projects that never adopted role tags keep the original group-default behaviour.
    group = {
        "queued": "backlog", "running": "started", "waiting_human": "started",
        "completed": "completed", "failed": "cancelled", "cancelled": "cancelled",
    }.get(business_status)
    if group is None:
        return None
    return State.objects.filter(project_id=project_id, group=group, default=True, archived_at__isnull=True).first() or \
        State.objects.filter(project_id=project_id, group=group, archived_at__isnull=True).order_by("sequence").first()


def sync_issue_state(*, issue, business_status: str, execution=None, event_id: str = "") -> None:
    """单一工作卡状态投影入口；旧调用无 execution 时保持原默认行为。"""
    if execution is not None:
        state, reason = resolve_issue_state_with_reason(issue=issue, execution=execution)
    else:
        state, reason = _target_state(str(issue.project_id), business_status), {"rule": "default", "cause": business_status}
    if state is None or issue.state_id == state.id:
        return
    previous_id = str(issue.state_id) if issue.state_id else ""
    issue.state = state
    issue.save(update_fields=["state", "updated_at"])
    if execution is not None:
        from .models import IssueStatusChange
        IssueStatusChange.objects.create(
            issue=issue, execution=execution, rule=reason.get("rule") or "default",
            from_state_id=previous_id, to_state_id=str(state.id),
            workflow_version_id=str((execution.frozen_context or {}).get("workflowVersionId") or ""),
            node_key=reason.get("node_key") or "", cause=reason.get("cause") or "", event_id=(event_id or "")[:64],
        )


def record_status_migration(*, issues, previous_state_ids: dict, target, user_id, event_id: str = "") -> None:
    """Audit one explicit migration batch from the administrator's point of view."""
    from .models import IssueStatusChange
    IssueStatusChange.objects.bulk_create([
        IssueStatusChange(
            issue=issue, rule=IssueStatusChange.Rule.MIGRATION,
            from_state_id=str(previous_state_ids.get(str(issue.id)) or ""), to_state_id=str(target.id),
            event_id=(event_id or "")[:64], actor_id=user_id,
        )
        for issue in issues
    ])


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
