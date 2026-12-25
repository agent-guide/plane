# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""节点事实 → 执行控制状态的聚合投影。

纯判定与数据库推进分离，便于完整组合测试。终态仍由引擎终态事件/受控取消
结算；本模块只处理 queued/running/waiting_human 的非终态投影。
"""
from __future__ import annotations


def aggregated_status(*, current: str, engine_run_ref: str, node_statuses: list[str]) -> str:
    from .state_machine import TERMINAL_STATUSES
    if current in TERMINAL_STATUSES or current == "blocked":
        return current
    if not engine_run_ref and current == "queued":
        return "queued"
    if any(s in ("running", "retrying") for s in node_statuses):
        return "running"
    if "waiting_human" in node_statuses:
        return "waiting_human"
    # PENDING=调度中；全部节点终态但 DAG 终态事件未到=结算中。两者都不得
    # 擅自推导 completed，终态权威仍在 DAG run。
    return "running"


def _sync_execution_projections(execution, event_id: str = ""):
    try:
        from .issue_state_sync import sync_issue_state
        from .execution_members import sync_execution_assignees
        sync_issue_state(issue=execution.issue, business_status=execution.business_status,
                        execution=execution, event_id=event_id)
        sync_execution_assignees(execution)
        from .child_issues import sync_child_issues
        sync_child_issues(execution, event_id)
    except Exception as exc:
        import logging
        # issue_state_projection_failed is a stable marker operators can alert on; execution
        # facts are already committed, only the card/assignee projection is behind.
        logging.getLogger("plane.orchestration").error(
            "issue_state_projection_failed execution=%s error=%s", execution.id, exc, exc_info=True)


def child_step_keys(execution) -> set[str]:
    """当前执行冻结定义中归子卡的步骤；调用方不得改读项目后来重绑的版本。"""
    from .child_scopes import child_cards
    from .execution_context import frozen_definition
    return set(child_cards(frozen_definition(execution)).owner)


def refresh_execution_status(execution, *, event_id: str):
    from .execution import transition_execution
    from .state_machine import TERMINAL_STATUSES
    if execution.business_status in TERMINAL_STATUSES:
        return execution
    records = list(execution.node_records.values("node_key", "status"))
    child_keys = child_step_keys(execution)
    # 分支等待只投影到子卡；主卡的等待确认必须来自主卡名下的步骤。
    # 子卡的运行/重试仍保留在整体聚合里，汇合前的其他状态也仍按执行中处理。
    node_statuses = [record["status"] for record in records
                     if not (record["node_key"] in child_keys and record["status"] == "waiting_human")]
    target = aggregated_status(
        current=execution.business_status,
        engine_run_ref=execution.engine_run_ref,
        node_statuses=node_statuses,
    )
    if target == execution.business_status:
        _sync_execution_projections(execution, event_id)
        return execution
    if execution.business_status == "queued" and execution.engine_run_ref:
        # started 事件迟到/丢失但节点回调已证明引擎启动：先走法定 queued→running，
        # 再进入等待，不扩张状态机转移表。
        execution = transition_execution(
            execution=execution, target="running", event_id=f"{event_id}:started")
    if target == execution.business_status:
        _sync_execution_projections(execution, event_id)
        return execution
    return transition_execution(execution=execution, target=target, event_id=event_id)
