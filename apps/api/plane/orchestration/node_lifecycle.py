# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""节点完成/失败的统一生命周期写入口。"""
from __future__ import annotations

from django.utils import timezone

from .execution_status import refresh_execution_status
from .models import BusinessApproval, NodeRuntimeRecord
from .reruns import rerun_blocks_node


def _stale_attempt(record, attempt) -> bool:
    if record is None or attempt is None:
        return False
    try:
        return int(attempt) < int(record.attempt)
    except (TypeError, ValueError):
        return True


def finish_node(*, execution, node_key: str, attempt, result: dict) -> dict:
    record = NodeRuntimeRecord.objects.filter(execution=execution, node_key=node_key).first()
    if _stale_attempt(record, attempt):
        return {"accepted": True, "status": "skipped", "reason": "stale_attempt"}
    if record is not None and (record.result or {}).get("skipped"):
        # 步骤已被跳过：迟到的结果不覆盖跳过记录，只留档。
        record.result = {**record.result, "lateOutput": str((result or {}).get("output") or "")[:4000]}
        record.save(update_fields=["result", "updated_at"])
        return {"accepted": True, "status": "skipped", "reason": "step_skipped"}
    skipped = (result or {}).get("status") == "skipped"
    status = NodeRuntimeRecord.Status.SKIPPED if skipped else NodeRuntimeRecord.Status.SUCCESS
    if record:
        record.status = status
        record.result = result or {}
        record.save()
    refresh_execution_status(execution, event_id=f"node-finish:{node_key}:{record.attempt if record else 0}")
    return {"accepted": True, "status": status}


def fail_node(*, execution, node_key: str, attempt, result: dict, event_id: str,
              engine_token: str = "") -> dict:
    from .execution_context import comment_failure, frozen_definition
    record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_key)
    if rerun_blocks_node(execution, node_key):
        return {"accepted": True, "status": "skipped", "reason": "rerun_pending"}
    if event_id.startswith("sensor-fail:") and engine_token != record.engine_token:
        return {"accepted": True, "status": "skipped", "reason": "stale_engine_token"}
    if _stale_attempt(record, attempt):
        return {"accepted": True, "status": "skipped", "reason": "stale_attempt"}
    if (record.result or {}).get("skipped"):
        return {"accepted": True, "status": "skipped", "reason": "step_skipped"}
    record.status = NodeRuntimeRecord.Status.FAILED
    incoming = result or {}
    prior = record.result or {}
    merged = {**prior, **incoming}
    if "error_normalized" not in incoming and "error_normalized" in prior:
        merged["error_normalized"] = prior["error_normalized"]
    raw_error = str(incoming.get("error") or "")
    if "retries exhausted" in raw_error:
        origin = ((prior.get("error_normalized") or {}).get("detail")
                  or prior.get("error") or "原因未知")
        merged["error"] = f"已自动重试仍失败：{origin}"
    record.result = merged
    record.save()
    BusinessApproval.objects.filter(
        execution=execution, node_ref=node_key, result=BusinessApproval.Result.PENDING,
    ).update(
        result=BusinessApproval.Result.EXPIRED if merged.get("timeout") else BusinessApproval.Result.CANCELLED,
        reason="确认已超时" if merged.get("timeout") else "节点已失败，确认单关闭",
        answered_at=timezone.now(),
    )
    # 自动分派的中间失败只留过程记录；人工接管或最终终止时才汇报一次。
    # 引擎末次失败带 retries exhausted；worker 的首次失败不带该标记。
    from .graph_utils import condition_branch_labels
    is_dispatch = bool(condition_branch_labels(frozen_definition(execution), node_key))
    if not is_dispatch or "retries exhausted" in raw_error:
        comment_failure(
            execution=execution, node_key=node_key, result=record.result,
            outcome="dispatch_failed" if is_dispatch else "failed",
            failure_code=str((record.result.get("error_normalized") or {}).get("code") or ""))
    refresh_execution_status(execution, event_id=f"node-fail:{node_key}:{record.attempt}")
    return {"accepted": True, "status": record.status}
