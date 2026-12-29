# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行绑定子卡（issue-workflow-status-design §8.2，2026-12-21 子卡划分）。

并行分支上开了「为此步骤创建子工作项」的步骤是一张子卡的起点，子卡管这条分支
往下的步骤，直到下一个起点或分支汇合（范围见 child_scopes）。子卡是一张真实的
子工作项：标题、状态、负责人、评论、附件都独立，挂在主卡下面。子卡的状态跟它
范围内正在执行或刚结束的那个步骤，全部步骤完成子卡才完成；汇合与否仍由节点
记录决定，用户怎么拖显示状态都不影响。

托管期间（执行未结束且名下步骤未全部收口）子卡的状态、父项和所属项目由流程维护。
"""

import re

from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, IntegerField, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from django.utils.html import escape

from plane.db.models.issue import Issue, IssueAssignee
from plane.db.models.project import ProjectMember

from .child_scopes import child_cards
from .models import ExecutionIssueLink, IssueStatusChange
from .node_runtime import NodeRuntimeRecord

MANAGED_FIELDS = ("state", "state_id", "parent", "parent_id", "project", "project_id")
# 步骤收口的状态：此后这个步骤不再影响子卡。
SETTLED_NODE_STATUSES = ("success", "skipped", "cancelled")
# 步骤算完成的收口状态（被取消的步骤不算完成）。
DONE_NODE_STATUSES = ("success", "skipped")


def link_step_keys(link) -> list[str]:
    """Keys of the steps a child card covers."""
    return list(link.execution.node_records.filter(issue_link=link).values_list("node_key", flat=True))


def current_step(by_key: dict, records: dict, step_keys: list[str]):
    """The step the card follows: the one running now, else the last one that ended.

    Nothing has started in this card yet → (None, None).
    """
    started = [(by_key[key], records[key]) for key in step_keys
               if key in records and records[key].status != NodeRuntimeRecord.Status.PENDING]
    if not started:
        return None, None
    active = [(node, record) for node, record in started
              if record.status in ("running", "retrying", "waiting_human", "failed")]
    return active[0] if active else started[-1]


def child_steps_active(execution, start_key: str) -> bool:
    """True while the run is live and at least one step of this card has not settled."""
    steps = NodeRuntimeRecord.objects.filter(
        execution=execution, issue_link__execution=execution, issue_link__node_key=start_key)
    first = steps.select_related("issue_link").first()
    if first is None:
        return True  # no step has been attached yet: the workflow still owns the card
    return steps.count() < first.issue_link.step_count or steps.exclude(status__in=SETTLED_NODE_STATUSES).exists()


def covered_step_keys(binding) -> set[str]:
    """Keys of the steps that write a child card rather than the main card."""
    definition = (binding.workflow_version.definition or {}) if binding and binding.workflow_version_id else {}
    return set(child_cards(definition).owner)


def managed_link(issue) -> ExecutionIssueLink | None:
    """The link that still owns this card's State, if any."""
    link = ExecutionIssueLink.objects.select_related("execution").filter(issue_id=issue.id).first()
    return link if link is not None and link.is_managed else None


def managed_child_error(issue, data) -> str | None:
    """Registry code for a plain edit of a workflow-managed child card, if any."""
    if not any(field in data for field in MANAGED_FIELDS):
        return None
    return "execution_state_locked" if managed_link(issue) is not None else None


def sync_child_issues(execution, event_id: str = "") -> None:
    """Bring every child card of this execution in line with its own steps.

    Called from the single projection entry, so node start, waiting, finish,
    failure, retry and cancellation all land here exactly once per change.
    """
    from .execution_context import frozen_definition
    definition = frozen_definition(execution)
    cards = child_cards(definition)
    if not cards.steps:
        return
    by_key = {node["key"]: node for node in definition.get("nodes") or []}
    records = {record.node_key: record for record in execution.node_records.filter(node_key__in=cards.owner)}
    links = {link.node_key: link for link in execution.issue_links.select_related("issue", "execution__issue")}
    for start, step_keys in cards.steps.items():
        node, record = current_step(by_key, records, step_keys)
        link = links.get(start)
        if node is None:
            # 名下的步骤还没开始过：没有卡可建。卡已经建过、而步骤被退回重置为待执行时，
            # 卡跟着回到待处理——不能挂着「完成」等上游重做。
            from .state_machine import TERMINAL_STATUSES
            if link is not None and execution.business_status not in TERMINAL_STATUSES:
                _project(execution, link, by_key, records, step_keys, event_id)
            continue
        if link is None:
            link = _create_child(execution, by_key[start], step_keys, node, record, by_key, definition)
            if link is None:
                continue
            links[start] = link
        # 把这张子卡名下的步骤挂到它上面：托管、等待和进度都按这些步骤算。
        execution.node_records.filter(node_key__in=step_keys).exclude(issue_link=link).update(issue_link=link)
        if link.step_count != len(step_keys):
            ExecutionIssueLink.objects.filter(id=link.id).update(step_count=len(step_keys))
            link.step_count = len(step_keys)
        _project(execution, link, by_key, records, step_keys, event_id)
        _sync_assignees(execution, link, node, record)


def _resolve(execution, by_key: dict, step_keys: list[str], records: dict):
    """The State the child card should be in, or None to leave it where it is."""
    from .issue_state_sync import _target_state, resolve_child_state
    if not any(records[key].status != "pending" for key in step_keys if key in records):
        # 范围内的步骤都还没开始（或刚被退回重置）：这张卡在排队等上游。
        return _target_state(str(execution.issue.project_id), "queued")
    return resolve_child_state(
        steps=[by_key[key] for key in step_keys],
        statuses={key: records[key].status for key in step_keys if key in records},
        dispatch_skipped={key for key in step_keys if key in records and (records[key].result or {}).get("dispatchSkipped")},
        execution_status=execution.business_status, project_id=str(execution.issue.project_id))


def _bot_for(execution, node):
    """The real creator: the step's own digital employee, or the team assistant."""
    from .bot_provisioning import ensure_bot_for_agent, ensure_workflow_bot
    workspace_id = str(execution.issue.workspace_id)
    if node.get("type") in ("ai", "condition") and node.get("expertId"):
        bot = ensure_bot_for_agent(agent_definition_id=str(node["expertId"]), workspace_id=workspace_id)
        if bot is not None:
            return bot
    return ensure_workflow_bot(workspace_id)


CHILD_TITLE_MAX = 80
CHILD_BRANCH_MAX = 40
CHILD_EXTRA_MAX = 20


def _title_line(value) -> str:
    return " ".join(str(value or "").split())


def _title_clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _norm_extra(text: str) -> str:
    return re.sub(r"[\s\-—–_·/／|｜，。、：:；;（）()「」《》]", "", str(text or "")).lower()


def is_redundant_extra(extra: str, *, parent: str = "", branch: str = "") -> bool:
    """第三段必须带来新信息（12-29 用户实证「任务单37｜客服部-提供货代数据｜提供货代数据」）：
    与父标题/分支名相同、或就是分支名的子串（含去掉部门前缀后的核心动作，如「提供货代数据」），
    都算重复，不能当第三段。仅多一两个字包装的（「请提供货代数据」）同样算重复。"""
    extra_n = _norm_extra(extra)
    if not extra_n:
        return True
    for seg in (parent, branch):
        seg_n = _norm_extra(seg)
        if seg_n and (extra_n == seg_n or (len(extra_n) >= 4 and seg_n.find(extra_n) >= 0)):
            return True
    core = _norm_extra(re.split(r"[-—–]", branch)[-1])
    # 子串判重只对有意义的长度生效，短分支名（如「b」）不能把正常归纳误杀。
    if len(core) >= 4 and (extra_n == core or (extra_n.find(core) >= 0 and len(extra_n) - len(core) <= 4)):
        return True
    return False


def deterministic_child_extra(*, branch_description: str = "", step_work: str = "",
                              parent_description: str = "", parent_title: str = "",
                              branch: str = "") -> str:
    """第三段的确定性归纳（AI 失败/不合法时的兜底）：分支描述 → 首步工作首句 →
    父任务说明首句，取第一个**不与前两段重复**的；单行、20 字内。
    都重复或全空才用「常规事项」。建卡即写入，任何情况下标题都是三段。"""
    from django.utils.html import strip_tags
    for raw in (branch_description, step_work, strip_tags(parent_description or "")):
        line = _title_line(raw)
        if not line:
            continue
        # 首句即可：完整句子比硬截断更可读；没有句读就按 20 字截。
        first = re.split(r"(?<=[。！？；.!?;])", line)[0].strip() or line
        candidate = _title_clip(first, CHILD_EXTRA_MAX)
        if is_redundant_extra(candidate, parent=parent_title, branch=branch):
            continue
        return candidate
    return "常规事项"


def compose_child_title(*, parent_title: str, branch_label: str = "", node_name: str = "",
                        custom: str = "") -> str:
    """子卡标题 = 父任务标题｜分支节点｜自定义内容（12-29 定案，AI 只负责第三段）。

    - 分支节点：分支标签，没配用起点步骤名；自定义内容：AI 归纳或确定性兜底，单行。
    - 三段始终完整：分支节点最多 40 字、第三段最多 20 字、父标题占剩余（至少 18 字），
      各自超长加省略号，不整段丢弃；父标题为空时只有后两段。
    纯函数，单测锁定；标题骨架在建卡时一次成型，之后只有第三段可被 AI 归纳替换。
    """
    parent = _title_line(parent_title)
    branch = _title_clip(_title_line(branch_label) or _title_line(node_name) or "分支任务", CHILD_BRANCH_MAX)
    extra = _title_clip(_title_line(custom), CHILD_EXTRA_MAX)
    if not parent:
        return _title_clip("｜".join(seg for seg in (branch, extra) if seg), CHILD_TITLE_MAX)
    budget = CHILD_TITLE_MAX - len(branch) - (len(extra) + 1 if extra else 0) - 1
    parent = _title_clip(parent, max(budget, 1))
    return "｜".join(seg for seg in (parent, branch, extra) if seg)


def _create_child(execution, start, step_keys, node, record, by_key: dict, definition: dict) -> ExecutionIssueLink | None:
    """首张卡标题按 compose_child_title 一次成型（父任务｜分支节点｜自定义内容）。"""
    from .issue_state_sync import CHILD_NODE_STATE_ROLES, _target_state
    from .signals import suppress_auto_start
    root = execution.issue
    state = _resolve(execution, by_key, step_keys, {record.node_key: record}) or _target_state(
        str(root.project_id), CHILD_NODE_STATE_ROLES.get(record.status, "running"))
    text = str(node.get("message") or node.get("prompt") or "").strip()
    initiator_id = None
    if execution.frozen_context:
        raw = (execution.frozen_context or {}).get("startedBy")
        initiator_id = str(raw) if raw else None
    # A retried or redone run reopens the step's original card instead of adding another one.
    earlier = ExecutionIssueLink.objects.filter(
        execution__issue_id=root.id, node_key=start["key"]).exclude(execution=execution).first()
    if earlier is not None:
        ExecutionIssueLink.objects.filter(id=earlier.id).update(
            execution=execution, initiated_by_id=initiator_id, projected_assignee_ids=[])
        return ExecutionIssueLink.objects.select_related("issue", "execution__issue").get(id=earlier.id)
    try:
        with transaction.atomic():
            with suppress_auto_start():
                # A range that was skipped or cancelled before its card was ever
                # created gets no card at all.
                if record.status in SETTLED_NODE_STATUSES:
                    return None
                # 多条入边时优先带标签的那条（与原行为一致），描述从同一条边取。
                branch_edge = next((edge for edge in (definition.get("edges") or [])
                                    if edge.get("target") == start["key"]
                                    and str(edge.get("label") or "").strip()),
                                   next((edge for edge in (definition.get("edges") or [])
                                         if edge.get("target") == start["key"]), {}))
                branch_label = str(branch_edge.get("label") or "").strip()
                title = compose_child_title(
                    parent_title=root.name, branch_label=branch_label,
                    node_name=str(start.get("name") or start["key"]),
                    # 建卡即写确定性归纳的第三段，任何时刻标题都是三段；
                    # AI 归纳成功后只替换这一段（child_titles.handle_child_title）。
                    custom=deterministic_child_extra(
                        branch_description=str(branch_edge.get("description") or ""),
                        step_work=text, parent_description=root.description_html,
                        parent_title=root.name, branch=branch_label or str(start.get("name") or start["key"])))[:255]
                child = Issue(
                    project=root.project, workspace=root.workspace, name=title,
                    description_html=f"<p>{escape(text)}</p>" if text else "<p></p>",
                    parent=root, state=state, priority="medium", created_by=_bot_for(execution, node))
                # The real creator is the system account, whatever the current request user is.
                child.save(disable_auto_set_user=True)
                link = ExecutionIssueLink.objects.create(
                    execution=execution, node_key=start["key"], issue=child, initiated_by_id=initiator_id)
                # 第三段由后台 AI 归纳后替换为更精练的说法；失败保留确定性归纳，
                # 标题始终是三段（child_titles.handle_child_title）。
                from .tasks import defer_command
                defer_command(
                    idempotency_key=f"child_title:{link.id}", task_name="orchestration.child_title",
                    payload={"linkId": str(link.id), "executionId": str(execution.id), "expectedTitle": title},
                    # 可选标题任务全局最多占用 1 个 worker 线程，主流程保留其余执行容量。
                    lock="orchestration:child-title")
                return link
    except IntegrityError:
        # Another writer created the same card first; adopt theirs.
        return ExecutionIssueLink.objects.select_related("issue").filter(
            execution=execution, node_key=start["key"]).first()


def _project(execution, link, by_key: dict, records: dict, step_keys: list[str], event_id: str) -> None:
    child = link.issue
    state = _resolve(execution, by_key, step_keys, records)
    if state is None or child.state_id == state.id:
        return
    previous_id = str(child.state_id) if child.state_id else ""
    Issue.objects.filter(id=child.id).update(state=state, updated_at=timezone.now())
    child.state_id = state.id
    IssueStatusChange.objects.create(
        issue=child, execution=execution, rule=IssueStatusChange.Rule.MAPPED,
        from_state_id=previous_id, to_state_id=str(state.id),
        workflow_version_id=str((execution.frozen_context or {}).get("workflowVersionId") or ""),
        node_key=link.node_key,
        cause=(current_step(by_key, records, step_keys)[1].status
               if current_step(by_key, records, step_keys)[1] is not None else "pending"),
        event_id=(event_id or "")[:64],
    )


def _sync_assignees(execution, link, node, record) -> None:
    """The current step's owner is the child card's owner: its digital employee, or the people it waits on."""
    from django.contrib.auth import get_user_model
    from .bot_provisioning import ensure_bot_for_agent
    from .issue_state_sync import approver_user_ids_of
    desired: dict[str, object] = {}
    settled = record.status in SETTLED_NODE_STATUSES
    if not settled and node.get("type") in ("ai", "condition") and node.get("expertId"):
        bot = ensure_bot_for_agent(
            agent_definition_id=str(node["expertId"]), workspace_id=str(execution.issue.workspace_id))
        if bot is not None:
            desired[str(bot.id)] = bot
    elif not settled and record.status == NodeRuntimeRecord.Status.WAITING_HUMAN:
        for user in get_user_model().objects.filter(id__in=approver_user_ids_of(node)):
            desired[str(user.id)] = user
    managed = set(link.projected_assignee_ids or [])
    for user_id in managed - desired.keys():
        IssueAssignee.objects.filter(issue_id=link.issue_id, assignee_id=user_id).delete()
    managed &= desired.keys()
    for user_id, user in desired.items():
        ProjectMember.objects.get_or_create(
            project_id=execution.issue.project_id, member=user, defaults={"role": 15, "is_active": True})
        if IssueAssignee.objects.get_or_create(
                issue_id=link.issue_id, assignee=user, defaults={"project_id": execution.issue.project_id}
        )[1]:
            managed.add(user_id)
    if managed != set(link.projected_assignee_ids or []):
        ExecutionIssueLink.objects.filter(id=link.id).update(projected_assignee_ids=sorted(managed))


def _steps_in(statuses) -> object:
    """Correlated: a step of *this* child card in one of the given statuses."""
    return Exists(NodeRuntimeRecord.objects.filter(issue_link_id=OuterRef("pk"), status__in=statuses))


def _steps_attached() -> object:
    """Correlated: how many step records this child card has so far."""
    return Coalesce(Subquery(
        NodeRuntimeRecord.objects.filter(issue_link_id=OuterRef("pk")).order_by()
        .values("issue_link_id").annotate(total=Count("id")).values("total")[:1],
        output_field=IntegerField()), 0)


def card_complete(done_statuses) -> object:
    """Correlated: every step of this child card has started and reached a done Status."""
    others = [status for status in NodeRuntimeRecord.Status.values if status not in done_statuses]
    return Exists(ExecutionIssueLink.objects.filter(pk=OuterRef("pk")).annotate(
        attached=_steps_attached()).filter(step_count=F("attached")).filter(
        _steps_in(done_statuses)).exclude(_steps_in(others)))


def active_child_issue_ids():
    """Cards the workflow still owns; automation and bulk edits must leave them alone."""
    return managed_card_links().values("issue_id")


def pending_card_approvals(link):
    """The open approvals of a child card's own steps."""
    return link.execution.approvals.filter(result="pending").filter(node_ref__in=link_step_keys(link))


def managed_card_links():
    """Links whose card the workflow still owns, for list annotations."""
    from .state_machine import TERMINAL_STATUSES
    return ExecutionIssueLink.objects.annotate(settled=card_complete(SETTLED_NODE_STATUSES)).exclude(
        settled=True).exclude(execution__business_status__in=list(TERMINAL_STATUSES))
