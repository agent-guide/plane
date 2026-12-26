# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""分派节点的人工选路（human-node-branch-selection-design §3）。

两种来路，同一张确认单、同一套收尾：
- 兜底：系统判断重试耗尽后转人工；
- 人工决定：人工确认节点配置了分支走向，其后的分派节点固定由处理人选择，从不调模型。
  审批人在确认单上选好即随通过一并写入；分派节点被重做单独重置时，在这里补发确认单。

恢复只写分派结果并剪掉未选中的分支，不执行上游业务节点。
"""

from django.db import transaction
from django.utils import timezone

from .execution_status import refresh_execution_status
from .graph_utils import condition_branch_labels, manual_dispatch_source, pruned_node_keys
from .dispatch_state import dispatch_config, dispatch_state, record_dispatch_attempt, selection_mode
from .models import BusinessApproval, BusinessApprovalCandidate
from .node_runtime import NodeRuntimeRecord
from .services import TeamDomainError

FALLBACK_QUESTION = "系统暂时无法判断下一步，请选择接下来要走的一步。"
HUMAN_DECIDED_QUESTION = "请选择下一步。"


def open_branch_selection(*, execution, node: dict, notify_failure: bool = False,
                          failure_code: str = "") -> BusinessApproval:
    labels = condition_branch_labels(_definition(execution), node["key"])
    options = [{"label": label, "value": label} for label in labels]
    human_decided = bool((node.get("dispatch") or {}).get("byHuman") or node.get("byHuman"))
    with transaction.atomic():
        locked = type(execution).objects.select_for_update().get(id=execution.id)
        approval, _ = BusinessApproval.objects.get_or_create(
            execution=locked, node_ref=node["key"], kind=BusinessApproval.Kind.BRANCH_SELECTION,
            result=BusinessApproval.Result.PENDING,
            defaults={
                "question": HUMAN_DECIDED_QUESTION if human_decided else FALLBACK_QUESTION,
                "options": options,
                "free_text": False,
            },
        )
        humans = locked.binding.team.members.filter(kind="human", enabled=True).select_related("user")
        approver_ids = [str(v) for v in (node.get("approverUserIds")
                        or (node.get("dispatch") or {}).get("approverUserIds") or [])]
        if approver_ids:
            # 指定了选择人：只发给他们；人选不了时由团队负责人/工作区管理员调整候选人。
            humans = humans.filter(user_id__in=approver_ids)
        BusinessApprovalCandidate.objects.bulk_create([
            BusinessApprovalCandidate(approval=approval, user=member.user)
            for member in humans if not approval.candidates.filter(user=member.user).exists()
        ])
        record, _ = NodeRuntimeRecord.objects.get_or_create(execution=locked, node_key=node["key"])
        result = dict(record.result or {})
        if not human_decided:
            result["error_normalized"] = {"code": "branch_selection_required"}
        if dispatch_config(node) and dispatch_state(result).get("status") != "waiting_human":
            result = record_dispatch_attempt(
                result, status="waiting_human",
                error={"code": "branch_selection_required", "detail": "Automatic dispatch needs a human choice"})
        NodeRuntimeRecord.objects.filter(id=record.id).update(
            status=NodeRuntimeRecord.Status.WAITING_HUMAN,
            result=result,
        )
    refresh_execution_status(execution, event_id=f"branch-selection:{approval.id}")
    if notify_failure:
        from .execution_context import comment_failure
        comment_failure(
            execution=execution, node_key=node["key"], result=result,
            outcome="handoff", failure_code=failure_code)
    return approval


def normalize_selection(*, definition: dict, node_key: str, selected: list) -> list[str]:
    """校验人所选分支：必须是该节点的合法分支；单选恰好一条，多选至少一条。"""
    node = next(n for n in definition.get("nodes", []) if n.get("key") == node_key)
    labels = condition_branch_labels(definition, node_key)
    chosen = list(dict.fromkeys(str(v).strip() for v in selected if str(v).strip()))
    if not chosen or any(v not in labels for v in chosen):
        raise TeamDomainError("next_step_required", "Choose one or more valid branches")
    if selection_mode(node) != "multiple" and len(chosen) != 1:
        raise TeamDomainError("next_step_required", "Choose exactly one branch")
    return chosen


def record_branch_choice(*, execution, node_key: str, selected: list,
                         complete_node: bool = True, source: str = "human",
                         expected_attempt: int | None = None) -> list[str]:
    """把选择写入真实分派源；新定义不创建或依赖内部 condition 记录。"""
    definition = _definition(execution)
    chosen = normalize_selection(definition=definition, node_key=node_key, selected=selected)
    node = next(n for n in definition.get("nodes", []) if n.get("key") == node_key)
    with transaction.atomic():
        execution = type(execution).objects.select_for_update().get(id=execution.id)
        if execution.business_status in ("completed", "failed", "cancelled"):
            raise TeamDomainError("approval_already_settled", "Execution is already terminal")
        record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_key)
        record = NodeRuntimeRecord.objects.select_for_update().get(id=record.id)
        if expected_attempt is not None and dispatch_config(node):
            current = (record.result or {}).get("dispatch") or {}
            if (int(current.get("attempt") or 1) != expected_attempt
                    or current.get("status") != "running"):
                raise TeamDomainError("approval_already_settled", "Dispatch attempt is stale")
        result = dict(record.result or {})
        result.pop("error", None)
        result.pop("error_normalized", None)
        if dispatch_config(node):
            result = record_dispatch_attempt(
                result, status="success", chosen=chosen, source=source)
        else:
            # 旧冻结快照继续在原 condition 记录中保存选择。
            result.update({"chosenBranches": chosen, "selectionSource": source})
        if complete_node or not dispatch_config(node):
            record.status = NodeRuntimeRecord.Status.SUCCESS
        record.result = result
        record.save(update_fields=["status", "result", "updated_at"])
        from .dispatch_state import choice_map
        choices = choice_map(NodeRuntimeRecord.objects.filter(
            execution=execution, status=NodeRuntimeRecord.Status.SUCCESS))
        choices[node_key] = chosen
        skipped_records = list(NodeRuntimeRecord.objects.filter(
            execution=execution, node_key__in=pruned_node_keys(definition, choices),
            status=NodeRuntimeRecord.Status.PENDING,
        ))
        for skipped in skipped_records:
            # 与普通跳过区分：这是本轮重新分派未选中的历史分支，子卡不能误记为本轮完成。
            skipped.status = NodeRuntimeRecord.Status.SKIPPED
            skipped.result = {**(skipped.result or {}), "dispatchSkipped": True}
            skipped.save(update_fields=["status", "result", "updated_at"])
    return chosen


def answer_branch_selection(*, approval: BusinessApproval, selected: list[str], content: dict | None = None) -> None:
    execution = approval.execution
    if content is not None:
        from .answer_content import persist_answer_content
        chosen = normalize_selection(
            definition=_definition(execution), node_key=approval.node_ref, selected=selected)
        approval.selected_branches = chosen
        persist_answer_content(
            approval=approval, content=content,
            apply_selection=lambda: record_branch_choice(
                execution=execution, node_key=approval.node_ref, selected=chosen))
    else:
        chosen = record_branch_choice(execution=execution, node_key=approval.node_ref, selected=selected)
        approval.selected_branches = chosen
        approval.save(update_fields=["selected_branches", "updated_at"])
    refresh_execution_status(execution, event_id=f"branch-selected:{approval.id}")


def apply_human_next_step(*, execution, node_ref: str, selected: list) -> list[str] | None:
    """人工确认节点通过时，把审批人选的下一步写到紧随的分派节点。

    必须在人工确认节点收口之前调用：传感器读到人工节点成功时分派节点已是成功，
    不会再把它当待执行节点拉起。节点未勾选「由审批人选下一步」时返回 None。
    """
    target = manual_dispatch_source(_definition(execution), node_ref)
    if target is None:
        return None
    is_source = target["key"] == node_ref
    chosen = record_branch_choice(
        execution=execution, node_key=target["key"], selected=selected,
        complete_node=not is_source)
    if not is_source:
        # 旧冻结快照保留人工源上的镜像字段。
        record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_ref)
        record.result = {**(record.result or {}), "chosenBranches": chosen}
        record.save(update_fields=["result", "updated_at"])
    return chosen


def requires_human_choice(*, definition: dict, node_ref: str) -> bool:
    return manual_dispatch_source(definition, node_ref) is not None


def retry_branch_selection(*, approval: BusinessApproval) -> None:
    from .node_runtime import AttemptReason, snapshot_attempt
    from .tasks import defer_command, node_lock
    execution = approval.execution
    node = next(n for n in _definition(execution).get("nodes", []) if n.get("key") == approval.node_ref)
    if node.get("byHuman"):
        # 这个节点从不调模型，没有可重试的自动分派。
        raise TeamDomainError("workflow_node_invalid", "Choose branches to continue")
    record = NodeRuntimeRecord.objects.select_for_update().get(execution=execution, node_key=approval.node_ref)
    if dispatch_config(node):
        result = record_dispatch_attempt(record.result, status="running", advance=True)
        dispatch_attempt = result["dispatch"]["attempt"]
        record.status = NodeRuntimeRecord.Status.RUNNING
        record.result = result
        record.save(update_fields=["status", "result", "updated_at"])
        approval.result = BusinessApproval.Result.SUPERSEDED
        approval.answered_at = timezone.now()
        approval.answered_by = None
        approval.save(update_fields=["result", "answered_at", "answered_by", "updated_at"])
        refresh_execution_status(execution, event_id=f"branch-retry:{approval.id}:{dispatch_attempt}")
        defer_command(
            idempotency_key=f"dispatch_call:{execution.id}:{approval.node_ref}:{record.attempt}:{dispatch_attempt}",
            task_name="orchestration.agent_invoke",
            payload={"executionId": str(execution.id), "nodeKey": approval.node_ref,
                     "attempt": dispatch_attempt, "dispatchOnly": True},
            lock=node_lock(str(execution.id), approval.node_ref))
        return
    attempt = snapshot_attempt(record, reason=AttemptReason.ASK_ANSWER, trigger="Retry automatic routing")
    record.failure_retries = 0
    record.human_answer = ""
    record.save(update_fields=["attempts", "attempt", "status", "trace", "result", "failure_retries",
                               "human_answer", "round_started_at", "updated_at"])
    approval.result = BusinessApproval.Result.SUPERSEDED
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
