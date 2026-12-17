# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""分派重试耗尽后的人工选路；恢复只写分派结果，不执行上游业务节点。"""

from django.db import transaction

from .execution_status import refresh_execution_status
from .graph_utils import condition_branch_labels, pruned_node_keys
from .models import BusinessApproval, BusinessApprovalCandidate
from .node_runtime import NodeRuntimeRecord
from .services import TeamDomainError


def open_branch_selection(*, execution, node: dict) -> BusinessApproval:
    labels = condition_branch_labels(_definition(execution), node["key"])
    options = [{"label": label, "value": label} for label in labels]
    with transaction.atomic():
        locked = type(execution).objects.select_for_update().get(id=execution.id)
        approval, _ = BusinessApproval.objects.get_or_create(
            execution=locked, node_ref=node["key"], kind=BusinessApproval.Kind.BRANCH_SELECTION,
            result=BusinessApproval.Result.PENDING,
            defaults={
                "question": "暂时无法自动确定处理方式，请选择接下来需要执行的分支。",
                "options": options,
                "free_text": False,
            },
        )
        humans = locked.binding.team.members.filter(kind="human", enabled=True).select_related("user")
        BusinessApprovalCandidate.objects.bulk_create([
            BusinessApprovalCandidate(approval=approval, user=member.user)
            for member in humans if not approval.candidates.filter(user=member.user).exists()
        ])
        NodeRuntimeRecord.objects.filter(execution=locked, node_key=node["key"]).update(
            status=NodeRuntimeRecord.Status.WAITING_HUMAN,
            result={"error_normalized": {"code": "branch_selection_required"}},
        )
    refresh_execution_status(execution, event_id=f"branch-selection:{approval.id}")
    return approval


@transaction.atomic
def answer_branch_selection(*, approval: BusinessApproval, selected: list[str]) -> None:
    execution = approval.execution
    definition = _definition(execution)
    node = next(n for n in definition.get("nodes", []) if n.get("key") == approval.node_ref)
    labels = condition_branch_labels(definition, approval.node_ref)
    selected = list(dict.fromkeys(str(v).strip() for v in selected if str(v).strip()))
    if not selected or any(v not in labels for v in selected):
        raise TeamDomainError("branch_unmatched", "Choose one or more valid branches")
    if node.get("selectionMode") != "multiple" and len(selected) != 1:
        raise TeamDomainError("branch_unmatched", "Choose exactly one branch")
    record = NodeRuntimeRecord.objects.select_for_update().get(execution=execution, node_key=approval.node_ref)
    result = dict(record.result or {})
    result.pop("error", None)
    result.pop("error_normalized", None)
    result.update({"chosenBranches": selected, "selectionSource": "human"})
    record.status = NodeRuntimeRecord.Status.SUCCESS
    record.result = result
    record.save(update_fields=["status", "result", "updated_at"])
    approval.selected_branches = selected
    approval.save(update_fields=["selected_branches", "updated_at"])
    choices = dict(NodeRuntimeRecord.objects.filter(
        execution=execution, status=NodeRuntimeRecord.Status.SUCCESS,
    ).values_list("node_key", "result__chosenBranches"))
    choices[approval.node_ref] = selected
    NodeRuntimeRecord.objects.filter(
        execution=execution, node_key__in=pruned_node_keys(definition, choices),
        status=NodeRuntimeRecord.Status.PENDING,
    ).update(status=NodeRuntimeRecord.Status.SKIPPED)
    refresh_execution_status(execution, event_id=f"branch-selected:{approval.id}")


def retry_branch_selection(*, approval: BusinessApproval) -> None:
    from .node_runtime import AttemptReason, snapshot_attempt
    from .tasks import defer_command, node_lock
    execution = approval.execution
    record = NodeRuntimeRecord.objects.select_for_update().get(execution=execution, node_key=approval.node_ref)
    attempt = snapshot_attempt(record, reason=AttemptReason.ASK_ANSWER, trigger="Retry automatic routing")
    record.failure_retries = 0
    record.human_answer = ""
    record.save(update_fields=["attempts", "attempt", "status", "trace", "result", "failure_retries",
                               "human_answer", "round_started_at", "updated_at"])
    approval.result = BusinessApproval.Result.SUPERSEDED
    from django.utils import timezone
    approval.answered_at = timezone.now()
    approval.answered_by = None
    approval.save(update_fields=["result", "answered_at", "answered_by", "updated_at"])
    refresh_execution_status(execution, event_id=f"branch-retry:{approval.id}:{attempt}")
    defer_command(idempotency_key=f"agent_call:{execution.id}:{approval.node_ref}:{attempt}",
                  task_name="orchestration.agent_invoke",
                  payload={"executionId": str(execution.id), "nodeKey": approval.node_ref, "attempt": attempt},
                  lock=node_lock(str(execution.id), approval.node_ref))


def _definition(execution) -> dict:
    from .execution_context import frozen_definition
    return frozen_definition(execution)
