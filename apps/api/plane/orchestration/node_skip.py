# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""把一步标记为「已跳过」（状态专项设计 §10：执行中的卡片进入下一步）。

不另起一次执行：同一次执行里，把目标步骤之前还没完成的步骤记为已跳过并写明原因，
流程自己往下走到目标步骤。被跳过步骤上正在干活的数字员工会尽快停下，迟到的结果不覆盖跳过记录。
"""
from django.db import transaction
from django.utils import timezone

from .graph_utils import ancestors
from .models import BusinessApproval, NodeRuntimeRecord
from .services import TeamDomainError

FINISHED = (NodeRuntimeRecord.Status.SUCCESS, NodeRuntimeRecord.Status.SKIPPED)


def node_was_skipped(execution_id: str, node_key: str) -> bool:
    """Whether a step was skipped by a person. Never raises: it runs on the failure
    path, where a lookup error must not hide the real failure."""
    try:
        record = NodeRuntimeRecord.objects.filter(execution_id=execution_id, node_key=node_key).first()
    except Exception as exc:  # noqa: BLE001 —— 查不动就当没跳过，让原本的失败处理照常走
        import logging
        logging.getLogger("plane.orchestration.worker").warning(
            "could not tell whether the step was skipped execution=%s node=%s: %s", execution_id, node_key, exc)
        return False
    return record is not None and bool((record.result or {}).get("skipped"))


def steps_between(execution, definition: dict, target_key: str) -> list[str]:
    """Steps before ``target_key`` that have not finished yet."""
    records = {record.node_key: record.status for record in execution.node_records.all()}
    return sorted(
        key for key in ancestors(definition, target_key)
        if records.get(key) not in FINISHED
    )


def skip_ahead(*, execution, target_key: str, reason: str, user_id) -> list[str]:
    """Skip everything unfinished before ``target_key`` so the run continues there.

    A step that still waits for a person, or failed, is in the way: it is never
    skipped, the caller has to deal with it first.
    """
    from .execution_context import frozen_definition
    reason = (reason or "").strip()
    if not reason:
        raise TeamDomainError("workflow_node_invalid", "A reason is required to skip a step")
    with transaction.atomic():
        execution = type(execution).objects.select_for_update().get(id=execution.id)
        definition = frozen_definition(execution)
        if target_key not in {node.get("key") for node in definition.get("nodes") or []}:
            raise TeamDomainError("workflow_node_invalid", "Unknown workflow step")
        between = steps_between(execution, definition, target_key)
        records = {record.node_key: record for record in execution.node_records.filter(node_key__in=between)}
        blocking = sorted(key for key in between if records[key].status in (
            NodeRuntimeRecord.Status.WAITING_HUMAN, NodeRuntimeRecord.Status.FAILED))
        if blocking:
            raise TeamDomainError(
                "handoff_blocked_by_step", "A step that waits for a person or failed lies before the target",
                )
        now = timezone.now()
        for key in between:
            record = records.get(key)
            if record is None:
                record = NodeRuntimeRecord.objects.create(execution=execution, node_key=key)
            # The reason, who skipped and where the work continues are kept on the step itself.
            record.status = NodeRuntimeRecord.Status.SUCCESS
            record.result = {
                **(record.result or {}),
                "skipped": True,
                "skipReason": reason[:2000],
                "skippedBy": str(user_id) if user_id else "",
                "skippedTo": target_key,
                "skippedAt": now.isoformat(),
            }
            record.save(update_fields=["status", "result", "updated_at"])
            BusinessApproval.objects.filter(
                execution=execution, node_ref=key, result=BusinessApproval.Result.PENDING,
            ).update(result=BusinessApproval.Result.SUPERSEDED, reason=f"步骤已跳过：{reason}"[:2000],
                     answered_at=now)
    from .execution_status import refresh_execution_status
    refresh_execution_status(execution, event_id=f"skip:{target_key}")
    return between
