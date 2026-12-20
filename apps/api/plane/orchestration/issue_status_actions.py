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


def _entry_nodes(binding) -> list[dict]:
    definition = binding.workflow_version.definition or {}
    targets = {edge.get("target") for edge in definition.get("edges") or []}
    return [node for node in definition.get("nodes") or [] if node.get("key") not in targets]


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
    binding = _binding_for(issue)
    if binding is None:
        return False
    from .issue_state_sync import _target_state
    default_running = _target_state(str(issue.project_id), "running")
    default_id = str(default_running.id) if default_running else None
    # A step that creates its own child card puts that Status on the child, not on
    # this card: only the overall running Status starts the run from here.
    return any(((default_id if node.get("childIssue") else node.get("issueStateId")) or default_id) == target_id
               for node in _entry_nodes(binding))


def available_issue_actions(issue):
    if issue.archived_at is not None:
        return {"binding": None, "execution": None, "actions": []}
    from .child_issues import managed_link
    link = managed_link(issue)
    if link is not None:
        # A workflow-managed child card has no start action of its own: it moves
        # with its step, and people advance it by answering that step's approval.
        approvals = link.execution.approvals.filter(
            result="pending", node_ref=link.node_key).order_by("created_at")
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
            } for approval in approvals],
        }
    entries = _entry_nodes(binding)
    from .agent_directory import resolve_agent_names
    agent_names = resolve_agent_names(
        [node.get("expertId") for node in entries if node.get("expertId")], str(issue.workspace_id))
    from .issue_state_sync import _target_state
    default_running = _target_state(str(issue.project_id), "running")
    # Starting a card keeps the platform's resume semantics: steps that already
    # succeeded in a failed run are not repeated, so the card may land elsewhere
    # than the entry column. The UI must be able to say that honestly.
    from .execution import will_resume_incomplete_run
    resumes = will_resume_incomplete_run(issue)
    return {
        "binding": binding, "execution": None,
        "actions": [{
            "id": f"start:{node['key']}", "kind": "start_execution",
            "targetNodeKey": node["key"], "targetStateId": node.get("issueStateId") or (
                str(default_running.id) if default_running else None),
            "label": f"Start {node.get('name') or node['key']}",
            "stepName": node.get("name") or node["key"],
            "agentDefinitionId": node.get("expertId"),
            "agentName": agent_names.get(node.get("expertId")),
            "resumesIncompleteRun": resumes,
        } for node in entries],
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
    if handoff_confirmation_required(issue, data):
        return "handoff_confirmation_required"
    return None


def execute_issue_action(*, issue, user, action_id, request_key):
    from .execution import start_execution
    from .services import TeamDomainError
    if not request_key or len(request_key) > 64:
        raise TeamDomainError("workflow_node_invalid", "requestKey is required and must be at most 64 characters")
    from .models import WorkItemExecution
    existing = WorkItemExecution.objects.filter(
        issue=issue, frozen_context__contains={"statusActionKey": request_key}).first() if request_key else None
    if existing is not None:
        return existing
    available = available_issue_actions(issue)
    action = next((item for item in available["actions"] if item["id"] == action_id), None)
    if action is None:
        raise TeamDomainError("workflow_node_invalid", "Workflow action is not currently available")
    if action["kind"] != "start_execution":
        raise TeamDomainError("workflow_node_invalid", "Answer the approval through its approval action")
    return start_execution(
        issue=issue, binding=available["binding"], user_id=user.id,
        action_request_key=request_key,
    )
