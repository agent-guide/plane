# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""持久子图重跑：数据库重置与 Airflow clear 之间的可恢复边界。"""
from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from .models import ExecutionRerun, NodeRuntimeRecord, WorkItemExecution
from .services import TeamDomainError

_ACTIVE = (ExecutionRerun.Status.PENDING, ExecutionRerun.Status.CLEARING)


def active_rerun(execution) -> ExecutionRerun | None:
    return execution.reruns.filter(status__in=_ACTIVE).order_by("-created_at").first()


def rerun_blocks_node(execution, node_key: str) -> bool:
    operation = active_rerun(execution)
    return bool(operation and node_key in (operation.affected_node_keys or []))


def create_rerun(*, execution, source_node_key: str, target_def: dict, feedback: str,
                 event_id: str, kind: str, requested_by=None, approval_id=None,
                 preserve_target_content: bool = False, answer_reason: str = "") -> tuple:
    from .execution_context import frozen_definition
    from .execution_status import refresh_execution_status
    from .graph_utils import descendants
    from .models import BusinessApproval
    from .node_runtime import AttemptReason, snapshot_attempt
    from .tasks import defer_command, execution_lock

    with transaction.atomic():
        ex = WorkItemExecution.objects.select_for_update().get(id=execution.id)
        if active_rerun(ex) is not None:
            raise TeamDomainError("rerun_conflict", "Another rerun is already active")
        definition = frozen_definition(ex)
        if approval_id is not None:
            approval = BusinessApproval.objects.select_for_update().get(id=approval_id, execution=ex)
            if approval.result != BusinessApproval.Result.PENDING:
                raise TeamDomainError("approval_already_settled", "Approval was already answered")
            approval.result = BusinessApproval.Result.REJECTED
            approval.answered_at = timezone.now()
            approval.answered_by = requested_by
            # 理由与去向随确认单落下：过程流里由本人这一条说全，不再另发系统回执。
            approval.reason = answer_reason
            approval.return_target = {
                "key": target_def["key"], "name": target_def.get("name") or target_def["key"],
                "action": "redispatch" if kind == "redispatch" else "redo"}
            approval.save(update_fields=["result", "answered_at", "answered_by", "reason", "return_target",
                                         "updated_at"])
        target = target_def["key"]
        if kind == "manual_retry":
            if ex.business_status in ("completed", "cancelled"):
                raise TeamDomainError("execution_already_terminal", "Only a failed execution can retry a failed node")
            target_record = ex.node_records.filter(node_key=target).first()
            if target_record is None or target_record.status != target_record.Status.FAILED:
                raise TeamDomainError("workflow_node_invalid", "Only a failed node can be retried")
        affected = {target} | descendants(definition, target)
        # source 必须在目标下游；非法显式 target 不得制造无关重置。
        if source_node_key not in affected:
            raise TeamDomainError("workflow_node_invalid", "Rerun target is not upstream of the approval")
        order = {n.get("key"): n.get("order", 0) for n in (definition.get("nodes") or [])}
        affected_keys = sorted(affected, key=lambda key: order.get(key, 0))
        by_key = {n.get("key"): n for n in (definition.get("nodes") or [])}
        # 退回说明随步骤落库：被退回的那一步看到「谁、在哪儿、要求做什么、为什么」，
        # 途中的其他人工步骤看到「上游已被退回，完成后请重新确认」。确认单重新打开时读它。
        from .execution import REDO_FEEDBACK_PREFIX
        handback = {
            "by": getattr(requested_by, "display_name", None) or getattr(requested_by, "email", None) or "",
            "fromName": str((by_key.get(source_node_key) or {}).get("name") or source_node_key),
            "action": "redispatch" if kind == "redispatch" else "redo",
            "reason": (feedback[len(REDO_FEEDBACK_PREFIX):] if feedback.startswith(REDO_FEEDBACK_PREFIX)
                       else feedback).strip(),
            "at": timezone.now().isoformat(),
        }
        target_is_human = (by_key.get(target) or {}).get("type") == "human_approval"
        for record in ex.node_records.filter(node_key__in=affected_keys):
            record.result = dict(record.result or {})
            record.result.pop("dispatchSkipped", None)  # 新一轮重新选择时，旧未选中标记不得残留。
            preserve_content = preserve_target_content and record.node_key == target
            if preserve_content:
                # 只重做分派：业务轮次、产出、附件和业务重试预算全部保留。
                from .dispatch_state import record_dispatch_attempt
                record.result = record_dispatch_attempt(record.result, status="pending", advance=True)
            else:
                if record.status != NodeRuntimeRecord.Status.PENDING:
                    snapshot_attempt(
                        record,
                        reason=(AttemptReason.MANUAL_RETRY if kind == "manual_retry" else AttemptReason.REDO_REJECT),
                        trigger=feedback[:2000],
                    )
                record.failure_retries = 0
            # 驳回意见交给被退回的那一步，重做和重派都带：数字员工在指令里读到它，
            # 人工同事在重新打开的确认单上看到它。途中的步骤不带意见，按新产出重跑。
            record.human_answer = "" if record.node_key != target or target_is_human else feedback
            if kind != "manual_retry" and (
                    record.node_key == target or (by_key.get(record.node_key) or {}).get("type") == "human_approval"):
                record.result["handback"] = {
                    **handback,
                    "kind": "return" if record.node_key == target else "upstream",
                    **({} if record.node_key == target else {
                        "targetName": str((by_key.get(target) or {}).get("name") or target)}),
                }
            record.status = NodeRuntimeRecord.Status.PENDING
            record.round_started_at = None
            record.save(update_fields=[
                "attempts", "attempt", "status", "trace", "result", "failure_retries",
                "human_answer", "round_started_at", "updated_at",
            ])
        BusinessApproval.objects.filter(
            execution=ex, node_ref__in=affected_keys, result=BusinessApproval.Result.PENDING,
        ).update(result=BusinessApproval.Result.SUPERSEDED,
                 reason="上游内容已更新，请重新确认", answered_at=timezone.now())
        operation = ExecutionRerun.objects.create(
            execution=ex, target_node_key=target, affected_node_keys=affected_keys,
            kind=kind, feedback=feedback, requested_by=requested_by,
        )
        if kind == "manual_retry" and ex.business_status == "failed":
            from .execution import transition_execution
            ex = transition_execution(
                execution=ex, target="running", event_id=event_id, allow_failed_retry=True)
        defer_command(
            idempotency_key=f"rerun:{operation.id}:0",
            task_name="orchestration.rerun_subgraph",
            payload={"rerunId": operation.id}, lock=execution_lock(ex.id),
        )
        ex = refresh_execution_status(ex, event_id=event_id)
        return ex, operation


def retry_failed_node(*, execution, node_key: str, requested_by) -> tuple:
    """在当前执行里重试失败节点；不新建整卡执行，不带驳回语义。"""
    from .execution_context import frozen_definition
    definition = frozen_definition(execution)
    target = next((node for node in (definition.get("nodes") or []) if node.get("key") == node_key), None)
    if target is None:
        raise TeamDomainError("workflow_node_invalid", "Unknown workflow node")
    return create_rerun(
        execution=execution, source_node_key=node_key, target_def=target,
        feedback="", event_id=f"manual-retry:{node_key}:{timezone.now().isoformat()}", kind="manual_retry",
        requested_by=requested_by,
    )


def handle_rerun(rerun_id: str) -> None:
    from .execution import on_engine_terminal
    from .execution_context import comment_failure
    from .tasks import defer_command, execution_lock
    from .worker import airflow_client_from_env

    operation = ExecutionRerun.objects.select_related(
        "execution", "execution__binding", "execution__binding__workflow_version",
        "execution__binding__workflow_version__workflow").get(id=rerun_id)
    if operation.status in (ExecutionRerun.Status.READY, ExecutionRerun.Status.CANCELLED):
        return
    ex = operation.execution
    if ex.business_status == "failed" and operation.kind == "manual_retry":
        # 清引擎前的并发窗口里 DAG 可能又报了 failed；只允许这条专用恢复链重开。
        from .execution import transition_execution
        ex = transition_execution(
            execution=ex, target="running", event_id=f"manual-retry:{operation.id}", allow_failed_retry=True)
        operation.execution = ex
    elif ex.business_status in ("completed", "failed", "cancelled"):
        operation.status = ExecutionRerun.Status.CANCELLED
        operation.completed_at = timezone.now()
        operation.save(update_fields=["status", "completed_at", "updated_at"])
        return
    operation.status = ExecutionRerun.Status.CLEARING
    operation.attempts += 1
    operation.save(update_fields=["status", "attempts", "updated_at"])
    try:
        version = ex.binding.workflow_version
        # frozen 版本可能与 binding 当前版本不同，按 frozen id 解析 DAG。
        from .models import WorkflowVersion
        version_id = (ex.frozen_context or {}).get("workflowVersionId")
        if version_id:
            version = WorkflowVersion.objects.select_related("workflow").get(id=version_id)
        client = airflow_client_from_env()
        client.rerun_subgraph(
            dag_id=f"wf_{version.workflow_id[-9:]}_v{version.version}",
            dag_run_id=f"exec-{ex.id[:12]}", task_ids=operation.affected_node_keys,
        )
    except Exception as exc:
        operation.error = str(exc)[:2000]
        if operation.attempts < 3 and ex.business_status not in ("completed", "failed", "cancelled"):
            operation.status = ExecutionRerun.Status.PENDING
            operation.save(update_fields=["status", "error", "updated_at"])
            defer_command(
                idempotency_key=f"rerun:{operation.id}:{operation.attempts}",
                task_name="orchestration.rerun_subgraph",
                payload={"rerunId": operation.id}, lock=execution_lock(ex.id),
                schedule_in={"seconds": 2 ** operation.attempts},
            )
            return
        operation.status = ExecutionRerun.Status.FAILED
        operation.completed_at = timezone.now()
        operation.save(update_fields=["status", "error", "completed_at", "updated_at"])
        comment_failure(execution=ex, node_key=operation.target_node_key,
                        result={"error": f"重新处理准备失败：{operation.error}"})
        on_engine_terminal(execution_id=ex.id, event_id=f"rerun-failed:{operation.id}",
                           engine_status="failed")
        return
    operation.status = ExecutionRerun.Status.READY
    operation.completed_at = timezone.now()
    operation.error = ""
    operation.save(update_fields=["status", "error", "completed_at", "updated_at"])
    from .execution_status import refresh_execution_status
    refresh_execution_status(ex, event_id=f"rerun-ready:{operation.id}")
