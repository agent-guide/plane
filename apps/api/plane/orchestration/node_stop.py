# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""运行中的一轮数字员工对话该不该停（并行执行设计 §6.5）。

取消（用户取消、驳回终止）在库里只是把执行和节点标记为已取消——正在跑的那一轮
是另一个任务，不会自己知道。2026-12-28 生产实证：用户取消后数字员工又跑了 62
秒，在业务系统新建了一份草稿、两次发起求助。所以必须显式把它停下：停止消费
事件并断开连接，网关在客户端断连后给数字员工发原生取消。

三种情况该停：
- skipped：这一步被人跳过（状态专项设计 §10，与 node_skip.node_was_skipped 同判据）；
- cancelled：这次执行被取消；
- ended：这次执行已失败或已完成——此时还在跑的那一轮一定是迟到的（重做只发生在
  等待确认的活动执行上，失败的执行走新建执行，新一轮不会在终态下合法发起）。
"""
from .models import NodeRuntimeRecord
from .state_machine import TERMINAL_STATUSES

SKIPPED = "skipped"
CANCELLED = "cancelled"
ENDED = "ended"


def turn_stop_reason(execution_id: str, node_key: str) -> str:
    """Why the turn for this step must stop: ``skipped`` / ``cancelled`` / ``ended``,
    or ``""`` when it must keep running. Never raises: it runs on the failure path and
    once per second from the stop watchdog, where a lookup error must not hide the
    real failure or break stopping."""
    try:
        row = (NodeRuntimeRecord.objects
               .filter(execution_id=execution_id, node_key=node_key)
               .values_list("result", "execution__business_status")
               .first())
    except Exception as exc:  # noqa: BLE001 —— 查不动就当不该停，让原本的失败处理照常走
        import logging
        logging.getLogger("plane.orchestration.worker").warning(
            "could not tell whether the turn must stop execution=%s node=%s: %s",
            execution_id, node_key, exc)
        return ""
    if row is None:
        return ""
    result, execution_status = row
    if (result or {}).get("skipped"):
        return SKIPPED
    if execution_status == "cancelled":
        return CANCELLED
    if execution_status in TERMINAL_STATUSES:
        return ENDED
    return ""
