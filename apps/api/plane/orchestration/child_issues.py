# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行绑定子卡（issue-workflow-status-design §8.2）。

发布了「为此步骤创建子工作项」的节点，一开始就得到一张真实的子工作项：
标题、状态、负责人、评论、附件都独立，挂在主卡下面。子卡的状态只看所属节点，
不看整体执行；汇合与否仍由节点记录决定，用户怎么拖显示状态都不影响。

托管期间（执行未结束且节点没收口）子卡的状态、父项和所属项目由流程维护。
"""

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.html import escape

from django.db.models import Exists, OuterRef

from plane.db.models.issue import Issue, IssueAssignee
from plane.db.models.project import ProjectMember

from .models import ExecutionIssueLink, IssueStatusChange
from .node_runtime import NodeRuntimeRecord

MANAGED_FIELDS = ("state", "state_id", "parent", "parent_id", "project", "project_id")
# 节点收口的状态：此后子卡恢复为普通卡片，可以自由编辑。
SETTLED_NODE_STATUSES = ("success", "skipped", "cancelled")


def child_nodes(definition: dict) -> dict[str, dict]:
    return {node.get("key"): node for node in (definition.get("nodes") or []) if node.get("childIssue")}


def managed_link(issue) -> ExecutionIssueLink | None:
    """The link that still owns this card's State, if any."""
    link = ExecutionIssueLink.objects.select_related("execution").filter(issue_id=issue.id).first()
    return link if link is not None and link.is_managed else None


def managed_child_error(issue, data) -> str | None:
    """Registry code for a plain edit of a workflow-managed child card, if any."""
    if not any(field in data for field in MANAGED_FIELDS):
        return None
    return "execution_state_locked" if managed_link(issue) is not None else None


def sync_child_issues(execution, event_id: str = "") -> None:
    """Bring every child card of this execution in line with its own node.

    Called from the single projection entry, so node start, waiting, finish,
    failure, retry and cancellation all land here exactly once per change.
    """
    from .execution_context import frozen_definition
    nodes = child_nodes(frozen_definition(execution))
    if not nodes:
        return
    records = {record.node_key: record for record in execution.node_records.filter(node_key__in=nodes)}
    links = {link.node_key: link for link in execution.issue_links.select_related("issue", "execution__issue")}
    for node_key, node in nodes.items():
        record = records.get(node_key)
        if record is None or record.status == NodeRuntimeRecord.Status.PENDING:
            continue  # the step has not started yet: no card to create
        link = links.get(node_key) or _create_child(execution, node, record)
        if link is None:
            continue
        _project(execution, link, node, record, event_id)
        _sync_assignees(execution, link, node, record)


def _bot_for(execution, node):
    """The real creator: the step's own digital employee, or the team assistant."""
    from .bot_provisioning import ensure_bot_for_agent, ensure_workflow_bot
    workspace_id = str(execution.issue.workspace_id)
    if node.get("type") in ("ai", "condition") and node.get("expertId"):
        bot = ensure_bot_for_agent(agent_definition_id=str(node["expertId"]), workspace_id=workspace_id)
        if bot is not None:
            return bot
    return ensure_workflow_bot(workspace_id)


def _create_child(execution, node, record) -> ExecutionIssueLink | None:
    from .issue_state_sync import resolve_child_state
    from .signals import suppress_auto_start
    root = execution.issue
    state = resolve_child_state(
        node=node, node_status=record.status, execution_status=execution.business_status,
        project_id=str(root.project_id))
    text = str(node.get("message") or node.get("prompt") or "").strip()
    name = str(node.get("name") or record.node_key)
    initiator_id = None
    if execution.frozen_context:
        raw = (execution.frozen_context or {}).get("startedBy")
        initiator_id = str(raw) if raw else None
    # A retried or redone run reopens the step's original card instead of adding another one.
    earlier = ExecutionIssueLink.objects.filter(
        execution__issue_id=root.id, node_key=record.node_key).exclude(execution=execution).first()
    if earlier is not None:
        ExecutionIssueLink.objects.filter(id=earlier.id).update(
            execution=execution, initiated_by_id=initiator_id, projected_assignee_ids=[])
        return ExecutionIssueLink.objects.select_related("issue", "execution__issue").get(id=earlier.id)
    try:
        with transaction.atomic():
            with suppress_auto_start():
                # A settled step (for example one cancelled before its card was ever
                # created) gets no card at all.
                if record.status in SETTLED_NODE_STATUSES:
                    return None
                child = Issue(
                    project=root.project, workspace=root.workspace, name=name,
                    description_html=f"<p>{escape(text)}</p>" if text else "<p></p>",
                    parent=root, state=state, priority="medium", created_by=_bot_for(execution, node))
                # The real creator is the system account, whatever the current request user is.
                child.save(disable_auto_set_user=True)
                return ExecutionIssueLink.objects.create(
                    execution=execution, node_key=record.node_key, issue=child, initiated_by_id=initiator_id)
    except IntegrityError:
        # Another writer created the same step's card first; adopt theirs.
        return ExecutionIssueLink.objects.select_related("issue").filter(
            execution=execution, node_key=record.node_key).first()


def _project(execution, link, node, record, event_id: str) -> None:
    from .issue_state_sync import resolve_child_state
    child = link.issue
    state = resolve_child_state(
        node=node, node_status=record.status, execution_status=execution.business_status,
        project_id=str(child.project_id))
    if state is None or child.state_id == state.id:
        return
    previous_id = str(child.state_id) if child.state_id else ""
    Issue.objects.filter(id=child.id).update(state=state, updated_at=timezone.now())
    child.state_id = state.id
    IssueStatusChange.objects.create(
        issue=child, execution=execution, rule=IssueStatusChange.Rule.MAPPED,
        from_state_id=previous_id, to_state_id=str(state.id),
        workflow_version_id=str((execution.frozen_context or {}).get("workflowVersionId") or ""),
        node_key=record.node_key, cause=record.status, event_id=(event_id or "")[:64],
    )


def _sync_assignees(execution, link, node, record) -> None:
    """The step's owner is the child card's owner: its digital employee, or the people it waits on."""
    from django.contrib.auth import get_user_model
    from .bot_provisioning import ensure_bot_for_agent
    from .issue_state_sync import approver_user_ids_of
    desired: dict[str, object] = {}
    settled = record.status in SETTLED_NODE_STATUSES
    if not settled and node.get("type") in ("ai", "condition") and node.get("expertId"):
        bot = ensure_bot_for_agent(
            agent_definition_id=str(node["expertId"]), workspace_id=str(execution.issue.workspace_id))
        if bot is not None:
            desired[str(bot.id)] = bot
    elif not settled and record.status == NodeRuntimeRecord.Status.WAITING_HUMAN:
        for user in get_user_model().objects.filter(id__in=approver_user_ids_of(node)):
            desired[str(user.id)] = user
    managed = set(link.projected_assignee_ids or [])
    for user_id in managed - desired.keys():
        IssueAssignee.objects.filter(issue_id=link.issue_id, assignee_id=user_id).delete()
    managed &= desired.keys()
    for user_id, user in desired.items():
        ProjectMember.objects.get_or_create(
            project_id=execution.issue.project_id, member=user, defaults={"role": 15, "is_active": True})
        if IssueAssignee.objects.get_or_create(
                issue_id=link.issue_id, assignee=user, defaults={"project_id": execution.issue.project_id}
        )[1]:
            managed.add(user_id)
    if managed != set(link.projected_assignee_ids or []):
        ExecutionIssueLink.objects.filter(id=link.id).update(projected_assignee_ids=sorted(managed))


def active_child_issue_ids():
    """Cards the workflow still owns; automation and bulk edits must leave them alone."""
    from .state_machine import TERMINAL_STATUSES
    settled = NodeRuntimeRecord.objects.filter(
        execution_id=OuterRef("execution_id"), node_key=OuterRef("node_key"),
        status__in=SETTLED_NODE_STATUSES)
    return ExecutionIssueLink.objects.exclude(
        execution__business_status__in=list(TERMINAL_STATUSES)).exclude(Exists(settled)).values("issue_id")
