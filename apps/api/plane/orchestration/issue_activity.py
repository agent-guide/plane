# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""What the team workflow is doing on each work item, for cards in lists and on boards.

The execution control status is an engine concept; people need three facts they
can act on: is something waiting for me, is something waiting for someone else,
and how many steps are running right now. These are read models over the per-node
facts, never a second source of truth.
"""

from django.db.models import Count, Exists, IntegerField, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce

from .models import BusinessApproval, NodeRuntimeRecord, WorkItemExecution
from .state_machine import TERMINAL_STATUSES

RUNNING_NODE_STATUSES = ["running", "retrying"]


def execution_activity_annotations(user_id) -> dict:
    """Correlated subqueries; every one of them is an index lookup on the issue."""
    active = WorkItemExecution.objects.filter(issue_id=OuterRef("id")).exclude(
        business_status__in=list(TERMINAL_STATUSES))
    pending = BusinessApproval.objects.filter(
        execution__issue_id=OuterRef("id"), result=BusinessApproval.Result.PENDING,
    ).exclude(execution__business_status__in=list(TERMINAL_STATUSES))
    running_steps = (
        NodeRuntimeRecord.objects.filter(
            execution__issue_id=OuterRef("id"),
            status__in=RUNNING_NODE_STATUSES,
        )
        .exclude(execution__business_status__in=list(TERMINAL_STATUSES))
        .order_by()
        .values("execution__issue_id")
        .annotate(count=Count("id", distinct=True))
        .values("count")[:1]
    )
    return {
        "execution_active": Exists(active),
        "execution_waiting": Exists(pending),
        # An approval with no candidates is open to the team's human members.
        "execution_waiting_for_user": Exists(
            pending.filter(Q(candidates__user_id=user_id) | Q(candidates__isnull=True))
        ),
        "execution_running_steps": Coalesce(Subquery(running_steps, output_field=IntegerField()), 0),
    }


def execution_activity_json(obj, user_id) -> dict:
    """Serializer payload; falls back to a direct lookup when the row isn't annotated."""
    names = ("execution_active", "execution_waiting", "execution_waiting_for_user", "execution_running_steps")
    annotated = [getattr(obj, name, None) for name in names]
    if all(value is not None for value in annotated):
        return {
            "execution_active": bool(annotated[0]),
            "execution_waiting": bool(annotated[1]),
            "execution_waiting_for_user": bool(annotated[2]),
            "execution_running_steps": annotated[3],
        }
    execution = WorkItemExecution.objects.filter(issue_id=obj.id).exclude(
        business_status__in=list(TERMINAL_STATUSES)).first()
    if execution is None:
        return {"execution_active": False, "execution_waiting": False, "execution_waiting_for_user": False,
                "execution_running_steps": 0}
    approvals = execution.approvals.filter(result=BusinessApproval.Result.PENDING)
    # 「等待我操作」只对登录用户计算：匿名读（user_id 为空）时 `candidates__user_id=None`
    # 会匹配联接产生的空行，把任何等待都误报成「等我处理」。
    mine = approvals.filter(Q(candidates__user_id=user_id) | Q(candidates__isnull=True)).exists() if user_id else False
    return {
        "execution_active": True,
        "execution_waiting": approvals.exists(),
        "execution_waiting_for_user": mine,
        "execution_running_steps": execution.node_records.filter(status__in=RUNNING_NODE_STATUSES).count(),
    }
