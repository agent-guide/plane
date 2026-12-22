# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""活跃节点 → 执行成员与 Plane 负责人投影。"""
from __future__ import annotations


def _active_refs_many(executions) -> dict[str, list[dict]]:
    from .execution_context import frozen_definition
    from .models import BusinessApproval, NodeRuntimeRecord
    executions = list(executions)
    by_id = {str(ex.id): ex for ex in executions}
    definitions = {key: frozen_definition(ex) for key, ex in by_id.items()}
    nodes_by_execution = {key: {n.get("key"): n for n in (definition.get("nodes") or [])}
                          for key, definition in definitions.items()}
    records = NodeRuntimeRecord.objects.filter(
        execution__in=executions, status__in=["running", "retrying", "waiting_human"])
    refs: dict[str, dict[tuple[str, str], dict]] = {key: {} for key in by_id}
    for record in records:
        key = str(record.execution_id)
        node = nodes_by_execution.get(key, {}).get(record.node_key) or {}
        if node.get("type") in ("ai", "condition") and node.get("expertId"):
            refs[key][("agent", str(node["expertId"]))] = {
                "kind": "agent", "agentDefinitionId": str(node["expertId"])}
    approvals = BusinessApproval.objects.filter(
        execution__in=executions, result=BusinessApproval.Result.PENDING,
    ).prefetch_related("candidates")
    active_records = [r for r in records if r.status == "waiting_human"]
    for approval in approvals:
        key = str(approval.execution_id)
        for record in active_records:
            if str(record.execution_id) != key or record.node_key != approval.node_ref:
                continue
            node = nodes_by_execution.get(key, {}).get(record.node_key) or {}
            if not _waits_for_person(node):
                continue
            for user_id in approval.candidates.values_list("user_id", flat=True):
                refs[key][("human", str(user_id))] = {"kind": "human", "userId": str(user_id)}
    return {key: list(value.values()) for key, value in refs.items()}


def _waits_for_person(node: dict) -> bool:
    """等真人处理的步骤：人工确认节点，以及等人选下一步的分派节点。

    分派节点只在指定了选择人时投影——未指定时兜底单发团队全体真人成员，
    与未指定审批人的人工确认节点一样不落到具体负责人。
    """
    if node.get("type") == "human_approval":
        return True
    return node.get("type") == "condition" and bool(node.get("approverUserIds"))


def _active_refs(execution) -> list[dict]:
    from .execution_context import frozen_definition
    definition = frozen_definition(execution)
    nodes = {n.get("key"): n for n in (definition.get("nodes") or [])}
    records = list(execution.node_records.filter(
        status__in=["running", "retrying", "waiting_human"]))
    refs: dict[tuple[str, str], dict] = {}
    for record in records:
        node = nodes.get(record.node_key) or {}
        if node.get("type") in ("ai", "condition") and node.get("expertId"):
            refs[("agent", str(node["expertId"]))] = {
                "kind": "agent", "agentDefinitionId": str(node["expertId"])}
        elif _waits_for_person(node) and record.status == "waiting_human":
            from .models import BusinessApproval
            approvals = BusinessApproval.objects.filter(
                execution=execution, node_ref=record.node_key, result=BusinessApproval.Result.PENDING,
            ).prefetch_related("candidates")
            for approval in approvals:
                for user_id in approval.candidates.values_list("user_id", flat=True):
                    refs[("human", str(user_id))] = {"kind": "human", "userId": str(user_id)}
    return list(refs.values())


def active_members_json_many(executions) -> dict[str, list[dict]]:
    from django.contrib.auth import get_user_model
    from .agent_directory import resolve_agent_names
    executions = list(executions)
    refs_by_execution = _active_refs_many(executions)
    refs = [ref for values in refs_by_execution.values() for ref in values]
    agent_ids = {r["agentDefinitionId"] for r in refs if r["kind"] == "agent"}
    user_ids = {r["userId"] for r in refs if r["kind"] == "human"}
    workspace_id = str(executions[0].issue.workspace_id) if executions else None
    names = resolve_agent_names(list(agent_ids), workspace_id) if agent_ids else {}
    users = {str(u.id): u for u in get_user_model().objects.filter(id__in=user_ids)} if user_ids else {}
    result = {}
    for execution in executions:
        members = []
        for ref in refs_by_execution[str(execution.id)]:
            if ref["kind"] == "agent":
                key = ref["agentDefinitionId"]
                members.append({"id": key, "kind": "agent", "name": names.get(key) or key.rsplit(":", 1)[-1]})
            else:
                user = users.get(ref["userId"])
                members.append({"id": ref["userId"], "kind": "human",
                                "name": (user.display_name or user.email) if user else "Unavailable member"})
        result[str(execution.id)] = members
    return result


def active_members_json(execution) -> list[dict]:
    return active_members_json_many([execution])[str(execution.id)]


def _active_members_json_legacy(execution) -> list[dict]:
    from django.contrib.auth import get_user_model
    from .agent_directory import resolve_agent_names
    refs = _active_refs(execution)
    agent_ids = {r["agentDefinitionId"] for r in refs if r["kind"] == "agent"}
    user_ids = {r["userId"] for r in refs if r["kind"] == "human"}
    names = resolve_agent_names(list(agent_ids), str(execution.issue.workspace_id)) if agent_ids else {}
    users = {str(u.id): u for u in get_user_model().objects.filter(id__in=user_ids)} if user_ids else {}
    result = []
    for ref in refs:
        if ref["kind"] == "agent":
            key = ref["agentDefinitionId"]
            result.append({"id": key, "kind": "agent", "name": names.get(key) or key.rsplit(":", 1)[-1]})
        else:
            user = users.get(ref["userId"])
            result.append({"id": ref["userId"], "kind": "human",
                           "name": (user.display_name or user.email) if user else "Unavailable member"})
    return result


def sync_execution_assignees(execution, *, terminal: bool = False) -> None:
    """只清理运行时自己创建的 IssueAssignee；用户原有手工指派不接管。"""
    from plane.db.models.issue import IssueAssignee
    from plane.db.models.project import ProjectMember
    from .bot_provisioning import ensure_bot_for_agent
    refs = [] if terminal else _active_refs(execution)
    desired_users = {}
    for ref in refs:
        if ref["kind"] == "agent":
            user = ensure_bot_for_agent(agent_definition_id=ref["agentDefinitionId"],
                                        workspace_id=str(execution.issue.workspace_id))
        else:
            from django.contrib.auth import get_user_model
            user = get_user_model().objects.filter(id=ref["userId"]).first()
        if user is not None:
            desired_users[str(user.id)] = user
    managed = set(execution.projected_assignee_ids or [])
    for user_id in managed - set(desired_users):
        IssueAssignee.objects.filter(issue=execution.issue, assignee_id=user_id).delete()
    managed -= managed - set(desired_users)
    for user_id, user in desired_users.items():
        ProjectMember.objects.get_or_create(
            project_id=execution.issue.project_id, member=user,
            defaults={"role": 15, "is_active": True})
        _, created = IssueAssignee.objects.get_or_create(
            issue=execution.issue, assignee=user,
            defaults={"project_id": execution.issue.project_id})
        if created:
            managed.add(user_id)
    if managed != set(execution.projected_assignee_ids or []):
        execution.projected_assignee_ids = sorted(managed)
        execution.save(update_fields=["projected_assignee_ids", "updated_at"])
