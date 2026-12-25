# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""工具节点运行时：确定性调用，失败进入与 AI 节点相同的引擎重试梯。"""
from __future__ import annotations

import json

from django.utils import timezone

from .execution_context import failure_retry_budget, frozen_definition
from .node_runtime import NodeRuntimeRecord
from .tool_registry import run_tool


def handle_tool_invoke(*, execution_id: str, node_key: str, attempt: int) -> None:
    from .models import WorkItemExecution
    execution = WorkItemExecution.objects.select_related(
        "binding", "binding__workflow_version", "issue").get(id=execution_id)
    definition = frozen_definition(execution)
    node = next((n for n in (definition.get("nodes") or []) if n.get("key") == node_key), None)
    if node is None or node.get("type") != "tool":
        raise ValueError(f"Tool node not found: {node_key}")
    record = NodeRuntimeRecord.objects.filter(execution=execution, node_key=node_key).first()
    if record is not None and int(attempt) < int(record.attempt):
        return
    if record is not None:
        record.round_started_at = timezone.now()
        record.save(update_fields=["round_started_at", "updated_at"])
    try:
        params = node.get("params") or {}
        if isinstance(params, str):
            params = json.loads(params) if params.strip() else {}
        if not isinstance(params, dict):
            raise ValueError("Tool node params must be a JSON object")
        config = {}
        connection_name = str(node.get("connection") or "").strip()
        if connection_name:
            from .connections import resolve_connection
            config = resolve_connection(workspace_id=str(execution.issue.workspace_id), name=connection_name) or {}
            if not config:
                raise ValueError(f"Connection not found: {connection_name}")
        output = run_tool(str(node.get("toolName") or ""), config, params)
    except Exception as exc:
        _mark_failure(record, definition, node_key, attempt, exc)
        raise
    from .output_artifacts import persist_large_text_output
    artifacts = persist_large_text_output(
        execution=execution, node_key=node_key, text=output, attempt=attempt)
    from .worker import _internal_node_call
    from .dispatch_state import dispatch_config, mark_business_completed
    if dispatch_config(node):
        if record is None:
            raise ValueError(f"Tool node has no runtime record: {node_key}")
        result = mark_business_completed(
            {"output": output, "conclusion": output, "artifacts": artifacts,
             "tool": str(node.get("toolName") or ""), "connection": connection_name},
            has_dispatch=True)
        record.result = result
        record.status = NodeRuntimeRecord.Status.RUNNING
        record.save(update_fields=["result", "status", "updated_at"])
        from .tasks import defer_command, node_lock
        try:
            defer_command(
                idempotency_key=f"dispatch_call:{execution.id}:{node_key}:{record.attempt}:1",
                task_name="orchestration.agent_invoke",
                payload={"executionId": str(execution.id), "nodeKey": node_key,
                         "attempt": 1, "dispatchOnly": True},
                lock=node_lock(str(execution.id), node_key))
        except Exception as exc:
            from .dispatch_state import record_dispatch_attempt
            record.status = NodeRuntimeRecord.Status.FAILED
            record.result = record_dispatch_attempt(
                record.result, status="failed",
                error={"code": "gateway_unreachable", "detail": str(exc)[:500]})
            record.result["error"] = str(exc)[:2000]
            record.result["error_normalized"] = {
                "code": "gateway_unreachable", "detail": str(exc)[:500]}
            record.save(update_fields=["status", "result", "updated_at"])
            raise
        return
    _internal_node_call(
        "POST", f"/api/internal/workflow-runs/{execution.engine_run_ref or execution.id}"
                f"/nodes/{node_key}/finish/",
        {"attempt": attempt,
         "result": {"output": output, "conclusion": output, "artifacts": artifacts,
                    "tool": str(node.get("toolName") or ""), "connection": connection_name}},
    )


def _mark_failure(record, definition, node_key: str, attempt: int, exc: Exception) -> None:
    if record is None:
        return
    budget = failure_retry_budget(definition, node_key)
    used = record.failure_retries
    NodeRuntimeRecord.objects.filter(id=record.id).update(
        status=(NodeRuntimeRecord.Status.RETRYING
                if used + 1 <= budget and budget > 0 else NodeRuntimeRecord.Status.FAILED),
        result={"error": str(exc)[:2000], "attempt": attempt},
    )
