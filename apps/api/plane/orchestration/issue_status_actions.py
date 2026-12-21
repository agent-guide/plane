# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""Explicit Issue workflow actions; a State alone never chooses a DAG target."""

from .state_machine import TERMINAL_STATUSES


def _binding_for(issue):
    from .models import ProjectTeamBinding
    return ProjectTeamBinding.objects.filter(
        project_id=issue.project_id, status=ProjectTeamBinding.Status.ACTIVE,
        workflow_version__isnull=False,
    ).select_related("workflow_version", "workflow_version__workflow").first()


def _active_execution(issue):
    from .models import WorkItemExecution
    return WorkItemExecution.objects.filter(issue=issue).exclude(
        business_status__in=list(TERMINAL_STATUSES)).order_by("-created_at").first()


def active_execution_state_update_locked(issue, data) -> bool:
    """Native passive edits stay compatible, but active execution State is managed."""
    if "state" not in data and "state_id" not in data:
        return False
    return _active_execution(issue) is not None


def _target_state_id(data) -> str | None:
    target = data.get("state") or data.get("state_id")
    if not target:
        return None
    return str(getattr(target, "id", target) or target)


def _startable_nodes(binding) -> list[dict]:
    """Steps a person may start a card from.

    The first steps of the flow are always startable. Any later step becomes
    startable only when an administrator gave it a manual action (§10); starting
    there skips everything upstream, which is why it is opt-in.
    """
    definition = binding.workflow_version.definition or {}
    targets = {edge.get("target") for edge in definition.get("edges") or []}
    nodes = definition.get("nodes") or []
    return [node for node in nodes if node.get("key") not in targets or node.get("action")]


def entry_actions_targeting(issue, target_id: str) -> list[dict]:
    """Entry steps a card lands on when it moves to ``target_id``.

    A step inside a child card puts that Status on the child, not on this card:
    only the overall running Status starts the run from here.
    """
    binding = _binding_for(issue)
    if binding is None:
        return []
    from .child_issues import covered_step_keys
    from .issue_state_sync import _target_state
    default_running = _target_state(str(issue.project_id), "running")
    default_id = str(default_running.id) if default_running else None
    covered = covered_step_keys(binding)
    return [node for node in _startable_nodes(binding)
            if ((default_id if node.get("key") in covered else node.get("issueStateId")) or default_id) == target_id]


def handoff_confirmation_required(issue, data) -> bool:
    """A plain State edit may not land on a workflow entry.

    Moving a card onto an entry Status means "start this work". That has to go
    through the explicit action with its confirmation, so no surface can leave a
    card sitting in an entry column with nothing running behind it.
    """
    if active_execution_state_update_locked(issue, data):
        return False
    target_id = _target_state_id(data)
    if target_id is None or str(issue.state_id) == target_id:
        return False
    return len(entry_actions_targeting(issue, target_id)) > 0


def _is_project_admin(user, project_id) -> bool:
    from plane.db.models import Project, ProjectMember, WorkspaceMember
    member = ProjectMember.objects.filter(project_id=project_id, member=user, is_active=True).first()
    if member is not None and member.role == 20:
        return True
    workspace_id = Project.objects.filter(id=project_id).values_list("workspace_id", flat=True).first()
    workspace_member = WorkspaceMember.objects.filter(member=user, workspace_id=workspace_id).first()
    return workspace_member is not None and workspace_member.role >= 20


def _action_allowed(action, user) -> bool:
    if not action.get("requiresAdmin"):
        return True
    return _is_project_admin(user, action["projectId"])


def _forward_handoffs(issue, execution, binding, user) -> list[dict]:
    """Steps a running card may be moved on to (状态专项设计 §10 有活动执行).

    Only a step an administrator opened as a manual entry, strictly downstream of
    a step that is active now, qualifies. Taking it stops the current run and
    restarts from that step, so nothing upstream is skipped by accident and an
    approval, a join or a dependency can never be jumped over sideways.
    """
    from .agent_directory import resolve_agent_names
    from .graph_utils import descendants
    from .issue_state_sync import _target_state
    definition = (execution.binding.workflow_version.definition or {})
    nodes = {node.get("key"): node for node in (definition.get("nodes") or [])}
    records = {record.node_key: record.status for record in execution.node_records.all()}
    active_keys = [key for key, status in records.items() if status in ("running", "retrying", "waiting_human")]
    if not active_keys:
        return []
    reachable: set[str] = set()
    for key in active_keys:
        reachable |= descendants(definition, key)
    default_running = _target_state(str(issue.project_id), "running")
    default_id = str(default_running.id) if default_running else None
    names = resolve_agent_names([node.get("expertId") for node in nodes.values() if node.get("expertId")],
                                str(issue.workspace_id))
    actions = []
    for key in sorted(reachable):
        node = nodes.get(key)
        if node is None or not node.get("action") or records.get(key) in ("success", "skipped"):
            continue
        # A step that still waits for a person, or failed, lies on the way: moving past it
        # would jump over an approval or hide a failure, so the target is not offered.
        from .graph_utils import ancestors
        if any(records.get(ancestor) in ("waiting_human", "failed") for ancestor in ancestors(definition, key)):
            continue
        action = _start_action(node, default_id, names, False, binding)
        action.update({"id": f"handoff:{key}", "kind": "handoff"})
        if user is None or _action_allowed(action, user):
            actions.append(action)
    return actions


def _start_action(node, default_id: str | None, agent_name, resumes: bool, binding) -> dict:
    config = node.get("action") or {}
    step_name = node.get("name") or node["key"]
    return {
        "id": f"start:{node['key']}",
        "kind": "start_execution",
        "targetNodeKey": node["key"],
        "targetStateId": node.get("issueStateId") or default_id,
        # Jira 式流转名称：管理员起的名字优先，没有就用「启动 + 步骤名」。
        "label": config.get("name") or f"Start {step_name}",
        "stepName": step_name,
        "agentDefinitionId": node.get("expertId"),
        "agentName": agent_name.get(node.get("expertId")),
        "resumesIncompleteRun": resumes,
        "requiresAdmin": (config.get("roles") or ["member"]) == ["admin"],
        "projectId": str(binding.project_id),
    }


def available_issue_actions(issue, user=None):
    if issue.archived_at is not None:
        return {"binding": None, "execution": None, "actions": []}
    from .child_issues import managed_link, pending_card_approvals
    link = managed_link(issue)
    if link is not None:
        # A workflow-managed child card has no start action of its own: it moves
        # with its steps, and people advance it by answering their approvals.
        approvals = pending_card_approvals(link).order_by("created_at")
        return {"binding": None, "execution": link.execution, "actions": [{
            "id": f"approval:{approval.id}", "kind": "approval",
            "approvalId": str(approval.id), "nodeKey": approval.node_ref, "label": "Answer approval",
        } for approval in approvals]}
    binding = _binding_for(issue)
    if binding is None:
        return {"binding": None, "execution": None, "actions": []}
    execution = _active_execution(issue)
    if execution is not None:
        approvals = execution.approvals.filter(result="pending").order_by("created_at")
        return {
            "binding": binding, "execution": execution,
            "actions": [{
                "id": f"approval:{approval.id}", "kind": "approval",
                "approvalId": str(approval.id), "nodeKey": approval.node_ref,
                "label": "Answer approval",
            } for approval in approvals] + _forward_handoffs(issue, execution, binding, user),
        }
    entries = _startable_nodes(binding)
    from .agent_directory import resolve_agent_names
    agent_names = resolve_agent_names(
        [node.get("expertId") for node in entries if node.get("expertId")], str(issue.workspace_id))
    from .issue_state_sync import _target_state
    default_running = _target_state(str(issue.project_id), "running")
    default_id = str(default_running.id) if default_running else None
    # Starting a card keeps the platform's resume semantics: steps that already
    # succeeded in a failed run are not repeated, so the card may land elsewhere
    # than the entry column. The UI must be able to say that honestly.
    from .execution import will_resume_incomplete_run
    resumes = will_resume_incomplete_run(issue)
    return {
        "binding": binding, "execution": None,
        "actions": [
            action for action in (_start_action(node, default_id, agent_names, resumes, binding) for node in entries)
            if user is None or _action_allowed(action, user)],
    }


def native_state_update_error(issue, data) -> str | None:
    """Registry code a plain State edit must be rejected with, if any.

    Every surface that edits a work item State ends in the same Issue endpoints,
    so the two rules live here once: an active execution owns the State, and a
    workflow entry may only be entered through its confirmed action.
    """
    if active_execution_state_update_locked(issue, data):
        return "execution_state_locked"
    from .child_issues import managed_child_error
    if managed_child_error(issue, data):
        return "execution_state_locked"
    target_id = _target_state_id(data)
    targets = entry_actions_targeting(issue, target_id) if target_id and str(issue.state_id) != target_id else []
    if len(targets) > 1:
        # 仅传 State 且目标不唯一：不能替用户猜要启动哪一步（§10 原生 API 兼容）。
        return "transition_target_required"
    if len(targets) == 1:
        return "handoff_confirmation_required"
    return None


def execute_issue_action(*, issue, user, action_id, request_key, expected_version: str = "", reason: str = ""):
    """Run one explicit action. ``expected_version`` is the card's State as the user
    saw it when confirming; if the card moved since, nothing happens (§10)."""
    from .execution import start_execution
    from .services import TeamDomainError
    if not request_key or len(request_key) > 64:
        raise TeamDomainError("workflow_node_invalid", "requestKey is required and must be at most 64 characters")
    if expected_version and str(expected_version) != str(issue.state_id or ""):
        raise TeamDomainError("work_item_status_conflict", "The work item moved to another status since it was opened")
    from .models import WorkItemExecution
    existing = WorkItemExecution.objects.filter(
        issue=issue, frozen_context__contains={"statusActionKey": request_key}).first() if request_key else None
    if existing is not None:
        return existing
    available = available_issue_actions(issue)
    action = next((item for item in available["actions"] if item["id"] == action_id), None)
    if action is None:
        raise TeamDomainError("workflow_node_invalid", "Workflow action is not currently available")
    if action["kind"] == "approval":
        raise TeamDomainError("workflow_node_invalid", "Answer the approval through its approval action")
    if not _action_allowed(action, user):
        raise TeamDomainError("workflow_action_forbidden", "You are not allowed to start this workflow step")
    if action["kind"] == "handoff":
        # 有活动执行（§10）：不另起执行。把目标步骤之前没完成的步骤记为已跳过并写明原因，
        # 同一次执行自己往下走到目标步骤。
        from .node_skip import skip_ahead
        current = _active_execution(issue)
        if current is None:
            raise TeamDomainError("execution_not_active", "This work item has no running workflow execution")
        skipped = skip_ahead(
            execution=current, target_key=action["targetNodeKey"],
            reason=str(reason or "").strip(), user_id=user.id)
        return current
    definition = available["binding"].workflow_version.definition or {}
    targets = {edge.get("target") for edge in definition.get("edges") or []}
    return start_execution(
        issue=issue, binding=available["binding"], user_id=user.id,
        action_request_key=request_key,
        # 不是流程第一步的入口动作：从这个步骤开始，上游记为已跳过。
        entry_node_key=action["targetNodeKey"] if action["targetNodeKey"] in targets else None,
    )


def repair_issue_status(issue):
    """状态修复（issue-workflow-status-design §11）：只按冻结流程和节点事实重算。

    只处理仍在执行的主卡和流程托管的子卡；没有活动执行、或已到终态的卡片原样返回——
    终态之后用户手工改过的状态是后续事实，任何修复都不得覆盖。
    """
    from .child_issues import managed_link
    from .execution_status import _sync_execution_projections
    from .services import TeamDomainError
    link = managed_link(issue)
    if link is not None:
        from .child_issues import sync_child_issues
        sync_child_issues(link.execution, event_id="repair")
        issue.refresh_from_db()
        return issue
    execution = _active_execution(issue)
    if execution is None:
        raise TeamDomainError("execution_not_active", "This work item has no running workflow execution to repair")
    _sync_execution_projections(execution, event_id="repair")
    issue.refresh_from_db()
    return issue
