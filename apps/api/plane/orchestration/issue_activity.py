# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""What the team workflow is doing on each work item, for cards in lists and on boards.

The execution control status is an engine concept; people need three facts they
can act on: is something waiting for me, is something waiting for someone else,
and how many steps are running right now. These are read models over the per-node
facts, never a second source of truth.
"""

from django.db.models import Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, When

from django.db.models.functions import Coalesce

from .child_issues import card_complete, managed_card_links
from .models import BusinessApproval, ExecutionIssueLink, NodeRuntimeRecord, WorkItemExecution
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
    # Managed = the run is live and at least one of the card's steps has not closed yet.
    managed = managed_card_links().filter(issue_id=OuterRef("id"))
    child_pending = BusinessApproval.objects.filter(
        result=BusinessApproval.Result.PENDING,
        node_ref=F("execution__node_records__node_key"),
        execution__node_records__issue_link__issue_id=OuterRef("id"),
    ).exclude(execution__business_status__in=list(TERMINAL_STATUSES))
    running = NodeRuntimeRecord.objects.filter(
        issue_link__issue_id=OuterRef("id"), status__in=RUNNING_NODE_STATUSES,
    ).exclude(execution__business_status__in=list(TERMINAL_STATUSES))
    return {
        "execution_active": Exists(active) | Exists(managed),
        "execution_managed_active": Exists(managed),
        "execution_waiting": Exists(pending) | Exists(child_pending),
        # An approval with no candidates is open to the team's human members.
        "execution_waiting_for_user": Exists(
            pending.filter(Q(candidates__user_id=user_id) | Q(candidates__isnull=True))
        ) | Exists(child_pending.filter(Q(candidates__user_id=user_id) | Q(candidates__isnull=True))),
        "execution_running_steps": Coalesce(Subquery(running_steps, output_field=IntegerField()), 0)
        + Case(When(Exists(running), then=1), default=0),
        **child_progress_annotations(),
    }


def child_progress_annotations() -> dict:
    """For a main card: how many child cards its run creates and where they are.

    Counted over the links of the card's latest run, by the status of each child's
    own steps, so the numbers always match the children on the board. The latest run
    is used whether or not it has ended: once a run finishes, the main card still
    shows "4 of 4" and the way in to its child cards.
    """
    latest_run = WorkItemExecution.objects.filter(issue_id=OuterRef(OuterRef("id"))).order_by(
        "-created_at").values("id")[:1]
    live_links = ExecutionIssueLink.objects.filter(execution_id__in=latest_run)

    def card_count(links):
        return Coalesce(Subquery(
            links.order_by().values("execution_id").annotate(total=Count("id")).values("total")[:1],
            output_field=IntegerField()), 0)

    def step_in(statuses: list[str]):
        return Exists(NodeRuntimeRecord.objects.filter(issue_link_id=OuterRef("pk"), status__in=statuses))

    # Done = every step of the card started and finished (skipped steps count as finished).
    done = card_complete(("success", "skipped"))

    return {
        "child_total": card_count(live_links),
        "child_done": card_count(live_links.filter(done)),
        "child_waiting": card_count(live_links.filter(step_in(["waiting_human"]))),
        "child_failed": card_count(live_links.filter(step_in(["failed"]))),
    }


def child_progress_json(issue) -> dict:
    """Child progress for a single card that was not loaded with the list annotations."""
    from .models import ExecutionIssueLink
    latest = WorkItemExecution.objects.filter(issue_id=issue.id).order_by("-created_at").first()
    links = ExecutionIssueLink.objects.filter(execution_id=latest.id).annotate(
        waiting=Exists(NodeRuntimeRecord.objects.filter(issue_link_id=OuterRef("pk"), status="waiting_human")),
        failed=Exists(NodeRuntimeRecord.objects.filter(issue_link_id=OuterRef("pk"), status="failed")),
        finished=card_complete(("success", "skipped")),
    ) if latest else []
    total = done = waiting = failed = 0
    for link in links:
        total += 1
        if link.finished:
            done += 1
        elif link.waiting:
            waiting += 1
        elif link.failed:
            failed += 1
    return {"child_total": total, "child_done": done, "child_waiting": waiting, "child_failed": failed}


def execution_managed_json(issue) -> dict | None:
    """How a card is tied to a workflow step: none for an ordinary card."""
    from .models import ExecutionIssueLink
    link = ExecutionIssueLink.objects.select_related("execution", "execution__issue").filter(
        issue_id=issue.id).first()
    if link is None:
        return None
    from .child_issues import current_step, link_step_keys
    from .execution_context import frozen_definition
    definition = frozen_definition(link.execution)
    by_key = {node.get("key"): node for node in definition.get("nodes") or []}
    records = {record.node_key: record for record in link.execution.node_records.all()}
    node, record = current_step(by_key, records, link_step_keys(link))
    return {
        "executionId": str(link.execution_id), "rootIssueId": str(link.execution.issue_id),
        "rootIssueName": link.execution.issue.name, "nodeKey": link.node_key,
        "nodeName": by_key.get(link.node_key, {}).get("name") or link.node_key, "managed": link.is_managed,
        # 当前步骤：子卡的状态和负责人跟它走
        "stepKey": record.node_key if record else None,
        "stepName": node.get("name") if node else None,
    }


def child_cards_json(execution) -> list[dict]:
    """The execution's child cards for the root card's runtime panel."""
    from .models import ExecutionIssueLink
    return [{
        "issueId": str(link.issue_id), "nodeKey": link.node_key, "name": link.issue.name,
        "stateId": str(link.issue.state_id) if link.issue.state_id else None,
    } for link in ExecutionIssueLink.objects.select_related("issue").filter(execution=execution)]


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
    from .child_issues import managed_link, pending_card_approvals
    link = managed_link(obj)
    if link is not None:
        # A managed child card reports its own steps, not the whole run. A card whose every
        # step has settled is an ordinary card again, even while the rest of the run goes on.
        running = link.execution.node_records.filter(issue_link=link, status__in=RUNNING_NODE_STATUSES).count()
        mine = pending_card_approvals(link).filter(Q(candidates__user_id=user_id) | Q(candidates__isnull=True))
        return {"execution_active": True, "execution_waiting": mine.exists() if user_id else not running,
                "execution_waiting_for_user": mine.exists() if user_id else False,
                "execution_running_steps": running}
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
