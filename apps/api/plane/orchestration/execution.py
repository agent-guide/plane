# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行域服务：inbox 事件消费驱动状态机（规格 docs/orchestration-state-machine-spec.md）。

语义逐条对应旧 runtime_execution_repository.transition_task_binding：
- 乐观锁（version+状态双条件 UPDATE，0 行即冲突）
- 终态副作用（清当前成员、记 completed_at）
- last_event_id 幂等锚；非法转移拒绝
七处调用点 → 事件类型映射见规格第 4 节。
"""

from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone as dj_tz

from .models import OrchestrationInbox, WorkItemExecution
from .redo_targets import BUSINESS_TYPES, REDO_ACTIONS
from .services import TeamDomainError
from .state_machine import TERMINAL_STATUSES, require_transition

# 引擎终态 → 业务终态（规格第 4 节调用点 5）
ENGINE_TERMINAL_MAP = {"success": "completed", "failed": "failed", "cancelled": "cancelled"}


def transition_execution(*, execution: WorkItemExecution, target: str, event_id: str,
                         allow_failed_retry: bool = False) -> WorkItemExecution:
    """核心转移：守卫 + 乐观锁 + 终态副作用。

    任何失败都不落库、不改内存对象（调用方按 TeamDomainError 处理）。
    failed→running 只供「重试失败节点」的专用恢复链显式开启；普通事件仍遵守终态吸收。
    """
    current = execution.business_status
    if not (allow_failed_retry and current == "failed" and target == "running"):
        require_transition(current, target)  # 非法转移 → InvalidTransition(400 语义)
    event_id = (event_id or "")[:64]  # last_event_id varchar(64)：幂等锚截断防 DataError
    terminal = target in TERMINAL_STATUSES
    now = dj_tz.now()
    updated = WorkItemExecution.objects.filter(
        id=execution.id,
        transition_version=execution.transition_version,  # 乐观锁
        business_status=current,                          # 状态双条件
    ).update(
        business_status=target,
        transition_version=F("transition_version") + 1,
        last_event_id=event_id,
        completed_at=now if terminal else None,
        updated_at=now,
    )
    if updated != 1:
        raise TeamDomainError("execution_transition_conflict", "Execution state changed concurrently")
    execution.refresh_from_db()
    # §6 投影（同库直写，失败不回滚——投影面非事实源）：
    # ① 状态打标；② 换牌（§7.3：agent handoff 上 bot、等待人工人上牌摘 bot）
    try:
        from .issue_state_sync import sync_issue_state
        issue = execution.issue
        sync_issue_state(issue=issue, business_status=target, execution=execution, event_id=event_id)
        from .execution_members import sync_execution_assignees
        sync_execution_assignees(execution, terminal=terminal)
        from .child_issues import sync_child_issues
        sync_child_issues(execution, event_id)
    except Exception as exc:
        import logging
        logging.getLogger("plane.orchestration").exception("issue projection failed: %s", exc)
    return execution



def _load_active(execution_id: str) -> WorkItemExecution:
    try:
        return WorkItemExecution.objects.get(id=execution_id)
    except WorkItemExecution.DoesNotExist:
        raise TeamDomainError("execution_not_found", "Execution not found")


# ---------------------------------------------------------------- 事件类型（规格第 4 节七调用点）


def on_engine_started(*, execution_id: str, event_id: str, engine_run_ref: str) -> WorkItemExecution:
    """调用点 1/2：受控启动/恢复 → queued→running（附引擎运行引用）。

    幂等：已在 running（引擎重投 started）时只补 run_ref 不再转移。
    """
    ex = _load_active(execution_id)
    if engine_run_ref:
        WorkItemExecution.objects.filter(id=ex.id).update(engine_run_ref=engine_run_ref)
    if ex.business_status == "running":
        return ex
    return transition_execution(execution=ex, target="running", event_id=event_id)


# 人工确认默认动作（v2 定案 2026-11-15）：通过 / 驳回——驳回=退回上游
# 重做（非终止；终止走卡片面板「取消执行」）。标签保持 ASCII 语义值，
# 用户文案由前端按 value 用 i18n 映射（DB 内中文标签在 SQL_ASCII 环境
# 会 UntranslatableCharacter）。
DEFAULT_HUMAN_OPTIONS = [
    {"label": "Approve", "value": "approve", "terminal": False},
    {"label": "Reject", "value": "reject", "terminal": True},
]

# 驳回重做反馈前缀：worker 注入端据此识别重做语境（追加「直接输出修订后
# 终稿」纪律）。模块级常量便于测试替换（SQL_ASCII 测试库不接受中文进 JSON）。
REDO_FEEDBACK_PREFIX = "【驳回修改要求】"

# 自定义表态选项被点到时，节点产出第一行的前缀（human-node-branch-selection-design
# §3.5）。与 REDO_FEEDBACK_PREFIX 同理做成模块级常量，供测试替换。
CHOSEN_OPTION_PREFIX = "所选表态："


def on_human_handoff(*, execution_id: str, event_id: str, member, node_ref: str = "human") -> WorkItemExecution:
    """调用点 3：引擎人工节点 → running→waiting_human + 设人工成员 + 建待审批。

    幂等：已在 waiting_human（事件重投/此前建单失败遗留）时跳过转移但仍
    保证待审批存在——审批建单失败不得静默丢待办。
    """
    ex = _load_active(execution_id)
    # 审批人解析（与审批单 assignee 同源，§7.3）：优先人工节点指定审批人
    from .execution_context import frozen_definition
    node = next((n for n in (frozen_definition(ex).get("nodes") or [])
                 if n.get("key") == node_ref), {})
    from .issue_state_sync import approver_user_ids_of
    approver_ids = approver_user_ids_of(node)
    approver_id = approver_ids[0] if approver_ids else None
    from .node_runtime import NodeRuntimeRecord
    record, _ = NodeRuntimeRecord.objects.get_or_create(execution=ex, node_key=node_ref)
    if record.status not in (NodeRuntimeRecord.Status.SUCCESS, NodeRuntimeRecord.Status.CANCELLED):
        record.status = NodeRuntimeRecord.Status.WAITING_HUMAN
        record.save(update_fields=["status", "updated_at"])
    _ensure_pending_approval(ex, member, node_ref, default_assignee_id=approver_id)
    from .execution_status import refresh_execution_status
    return refresh_execution_status(ex, event_id=event_id)


def _ensure_pending_approval(execution, member, node_ref: str = "human", *, default_assignee_id=None) -> None:
    """到达人工节点时落待审批（幂等：同执行同节点已有 pending 不重复建）。

    问题/选项/自由文本来自发布版本 definition 的人工节点（快照语义——
    后续画布编辑不影响已发布执行的审批内容）。
    """
    from .models import BusinessApproval
    if BusinessApproval.objects.filter(
            execution=execution, node_ref=node_ref,
            result=BusinessApproval.Result.PENDING).exists():
        return
    node = None
    try:
        from .execution_context import frozen_definition
        definition = frozen_definition(execution)
        candidates = [n for n in (definition.get("nodes") or []) if n.get("type") == "human_approval"]
        node = next((n for n in candidates if n.get("key") == node_ref), candidates[0] if candidates else None)
    except Exception:
        node = None
    # 默认选项英文文案（本地测试库 SQL_ASCII 不收非 ASCII JSON；label 由
    # 画布 definition 提供，缺省时前端有 approve/reject 既有文案兜底）
    options = (node or {}).get("options") or DEFAULT_HUMAN_OPTIONS
    # 键名规范化（2026-11-05）：画布序列化历史写 terminate、审批消费端读
    # terminal——键名分叉使所有选项终止性丢失（点「终止」也会继续执行）。
    # 双键兼容读取，落库一律 terminal。
    options = [{
        "label": o.get("label", ""),
        "value": o.get("value"),
        "terminal": bool(o.get("terminal", o.get("terminate", False))),
    } for o in options if isinstance(o, dict) and o.get("label")]
    # 问句只携带本节点直接上游产出；并行兄弟与无关祖先不得串入确认单。
    question = (node or {}).get("message") or ""
    try:
        from .node_runtime import NodeRuntimeRecord
        parent_keys = {
            e.get("source") for e in (definition.get("edges") or [])
            if e.get("target") == node_ref
        }
        order_by_key = {n.get("key"): n.get("order", 0) for n in (definition.get("nodes") or [])}
        priors = sorted(
            NodeRuntimeRecord.objects.filter(
                execution=execution, status=NodeRuntimeRecord.Status.SUCCESS,
                node_key__in=parent_keys),
            key=lambda r: order_by_key.get(r.node_key, 0),
        )
        contents = [(((p.result or {}).get("conclusion") or (p.result or {}).get("output") or "").strip())
                    for p in priors]
        from .answer_content import direct_parent_answer_context, without_asset_references
        reference_ids, _context_attachments = direct_parent_answer_context(execution, definition, node_ref)
        contents = [without_asset_references(content, reference_ids) for content in contents]
        contents = [c for c in contents if c]
        if contents:
            question = (question + "\n\n" if question else "") + "\n\n".join(contents)
    except Exception:
        pass
    from .issue_state_sync import approver_user_ids_of
    candidate_ids = approver_user_ids_of(node or {})
    member_user_id = getattr(member, "user_id", None)
    if not candidate_ids and member_user_id:
        candidate_ids = [str(member_user_id)]
    if not candidate_ids and default_assignee_id:
        candidate_ids = [str(default_assignee_id)]
    approval = BusinessApproval.objects.create(
        execution=execution, node_ref=node_ref, options=options,
        question=question,
        free_text=bool((node or {}).get("freeText")),
    )
    from .models import BusinessApprovalCandidate
    BusinessApprovalCandidate.objects.bulk_create([
        BusinessApprovalCandidate(approval=approval, user_id=user_id)
        for user_id in candidate_ids
    ])
    from .node_runtime import NodeRuntimeRecord
    target_record = NodeRuntimeRecord.objects.filter(execution=execution, node_key=node_ref).first()
    if target_record is not None and target_record.human_answer:
        approval.question = ((approval.question or "").rstrip()
                             + "\n\n" + RETURN_REASON_PREFIX + target_record.human_answer.strip())
        approval.save(update_fields=["question", "updated_at"])
        target_record.human_answer = ""
        target_record.save(update_fields=["human_answer", "updated_at"])


def _as_uuid(value):
    if not value:
        return None
    try:
        from uuid import UUID
        return str(UUID(str(value)))
    except (ValueError, TypeError):
        return None


def on_human_resume(*, execution_id: str, event_id: str, node_ref: str | None = None) -> WorkItemExecution:
    """只收口被答复的人工节点；其他并行等待点保持不变。"""
    ex = _load_active(execution_id)
    from .node_runtime import NodeRuntimeRecord
    records = NodeRuntimeRecord.objects.filter(
        execution=ex,
        status__in=[NodeRuntimeRecord.Status.RUNNING, NodeRuntimeRecord.Status.WAITING_HUMAN],
    )
    if node_ref is not None:
        records = records.filter(node_key=node_ref)
    else:
        # 兼容内部旧调用：仅在等待点唯一时允许省略 node_ref，绝不批量收口。
        from .execution_context import frozen_definition
        human_keys = {
            n.get("key") for n in (frozen_definition(ex).get("nodes") or [])
            if n.get("type") == "human_approval"
        }
        scoped = records.filter(node_key__in=human_keys) if human_keys else records
        if scoped.count() != 1:
            raise TeamDomainError("execution_resume_conflict", "Exactly one waiting human node is required")
        records = scoped
    record = records.first()
    if record is None:
        raise TeamDomainError("execution_resume_conflict", "Execution has no matching waiting human node")
    record.status = NodeRuntimeRecord.Status.SUCCESS
    # 这一轮确认已完成，退回说明不再留给之后重新打开的确认单。
    record.result = {**(record.result or {}), "resumedBy": event_id}
    record.result.pop("handback", None)
    record.save(update_fields=["status", "result", "updated_at"])
    from .execution_status import refresh_execution_status
    return refresh_execution_status(ex, event_id=event_id)


def on_human_redo(*, execution_id: str, node_ref: str, feedback: str, event_id: str,
                  target_node_ref: str | None = None, requested_by=None, approval_id=None,
                  redo_action: str = "redo_content", answer_reason: str = "") -> tuple:
    """驳回重做：把工作退回上游某一步——重做是带着意见重做这一步，重派是工作结果保留、只重新决定下一步。

    重做的对象是上游的数字员工或工具步骤（人工步骤走 on_human_return）；可以退回
    上游任意一步，未指定时退给最近的一步。
    """
    if redo_action not in REDO_ACTIONS:
        raise TeamDomainError("workflow_node_invalid", "Unknown redo action")
    ex = _load_active(execution_id)
    from .execution_context import frozen_definition
    from .redo_targets import resolve_redo_target, started_step_keys
    definition = frozen_definition(ex)
    target_def, _options, reason = resolve_redo_target(
        definition=definition, node_key=node_ref, action=redo_action, requested=target_node_ref,
        started=started_step_keys(ex),
        types={"ai", "tool"} if redo_action == "redo_content" else BUSINESS_TYPES)
    if reason == "target_required":
        raise TeamDomainError("redo_target_required", "Choose which upstream step to redo")
    if reason == "not_dispatchable":
        raise TeamDomainError("workflow_node_invalid", "This step cannot decide the next step again")
    if reason is not None:
        raise TeamDomainError("redo_no_upstream", "No upstream step to redo from")
    if not feedback.startswith(REDO_FEEDBACK_PREFIX):
        feedback = f"{REDO_FEEDBACK_PREFIX}{feedback}"
    from .reruns import create_rerun
    ex, _ = create_rerun(execution=ex, source_node_key=node_ref, target_def=target_def,
                         feedback=feedback, event_id=event_id,
                         kind="redispatch" if redo_action == "redispatch" else "redo",
                         requested_by=requested_by, approval_id=approval_id,
                         preserve_target_content=(redo_action == "redispatch" and bool(target_def.get("dispatch"))),
                         answer_reason=answer_reason)
    return ex, target_def


RETURN_REASON_PREFIX = "【下游退回】"


def on_human_return(*, execution_id: str, node_ref: str, feedback: str, event_id: str,
                    target_node_ref: str | None = None, requested_by=None, approval_id=None,
                    answer_reason: str = "") -> tuple:
    """退回上游人工节点；与 AI 重做共用持久子图重跑边界。可以退回上游任意一个人工步骤。"""
    ex = _load_active(execution_id)
    from .execution_context import frozen_definition
    from .redo_targets import nearest_options, redo_options, started_step_keys
    definition = frozen_definition(ex)
    candidates = [n for n in redo_options(definition, node_ref, started=started_step_keys(ex))
                  if n.get("type") == "human_approval"]
    target_def = next((n for n in candidates if n.get("key") == target_node_ref), None)
    if target_def is None:
        nearest = nearest_options(candidates)
        if target_node_ref is None and len(nearest) == 1:
            target_def = nearest[0]
        elif len(nearest) > 1:
            raise TeamDomainError("redo_target_required", "Choose which upstream step to return to")
        else:
            raise TeamDomainError("redo_no_upstream", "No upstream human node to return to")
    from .reruns import create_rerun
    ex, _ = create_rerun(execution=ex, source_node_key=node_ref, target_def=target_def,
                         feedback=feedback, event_id=event_id, kind="return",
                         requested_by=requested_by, approval_id=approval_id, answer_reason=answer_reason)
    return ex, target_def

def on_agent_ask(*, execution_id: str, event_id: str, node_ref: str, question: str,
                 options: list | None = None, free_text: bool = True) -> WorkItemExecution:
    """agent 能力化求助（2026-11-05 定案）：AI 节点执行中发现缺数据/有矛盾 →
    running→waiting_human + 建审批单（问题=agent 提问）。

    与 human_handoff 的区别：节点不结束（保持 RUNNING），答复后同节点
    重跑（attempt+1，prompt 注入人工补充）——图上无人工节点、无分支，
    人工介入完全由 agent 运行时发起。幂等同 handoff：已等待时仅保证
    待审批存在。

    options/free_text 为结构化求助（2026-11-13）：模型可给出「通过/驳回」或
    选项按钮（confirm/choice），缺省仍是自由文本（text）。

    执行已取消/失败/完成时明确拒绝（execution_already_terminal，409 语义）：
    此前走到状态机才被拦下，抛出的是没人处理的 InvalidTransition，数字员工
    只看到「求助登记失败（500）」（12-28 生产实证：取消后迟到的两次求助）。
    """
    ex = _load_active(execution_id)
    if ex.business_status in TERMINAL_STATUSES:
        raise TeamDomainError("execution_already_terminal",
                              "Execution already ended: the ask cannot be registered")
    from .execution_status import child_step_keys
    if ex.business_status == "waiting_human" or node_ref in child_step_keys(ex):
        # 子卡 Agent 求助只让所属子卡等待；主卡不先跳转再被聚合拉回。
        execution = ex
    else:
        # member 不传（哨兵 _UNSET）：求助等待期间仍是该 agent 在执行，
        # 牌不换（曾传 None 被 §7.3 投影摘掉 bot——卡片负责人凭空消失）
        execution = transition_execution(execution=ex, target="waiting_human", event_id=event_id)
    from .models import BusinessApproval
    if not BusinessApproval.objects.filter(
            execution=execution, node_ref=node_ref,
            result=BusinessApproval.Result.PENDING).exists():
        # 键名规范化与 human_handoff 同：落库一律 terminal；非法项剔除
        opts = [{
            "label": o.get("label", ""),
            "value": o.get("value"),
            "terminal": bool(o.get("terminal", False)),
        } for o in (options or []) if isinstance(o, dict) and o.get("label")]
        BusinessApproval.objects.create(
            execution=execution, node_ref=node_ref,
            question=question[:2000] or "请补充资料",
            options=opts, free_text=bool(free_text),
        )
    # 节点级状态同步（2026-11-14）：agent 求助 → 节点置 waiting_human，使
    # Airflow 观察循环把「暂停等人工」与「卡死 running」区分开，避免被
    # execution_timeout 误判重试（WB-4005 双线竞态实证）。
    from .node_runtime import NodeRuntimeRecord
    record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_ref)
    record.status = NodeRuntimeRecord.Status.WAITING_HUMAN
    record.save(update_fields=["status", "updated_at"])
    from .execution_status import refresh_execution_status
    return refresh_execution_status(execution, event_id=event_id)


def on_ask_answered(*, execution_id: str, event_id: str) -> WorkItemExecution:
    """agent 求助已答复：waiting_human→running（节点保持 RUNNING，区别于
    human_resume 的「人工节点收口 success」）。节点重跑由作答端点发
    agent.invoke（attempt+1，payload 带答复）驱动，不在此处。

    同一次执行里几个步骤先后提问时，答完第一个执行已回到 running：再答第二个
    不需要切换状态，执行仍在进行（12-21 生产回归实证：此前按冲突抛错，
    第二个答复 500 且步骤留在 waiting_human，再无入口可推进）。
    """
    ex = _load_active(execution_id)
    if ex.business_status == "running":
        return ex
    if ex.business_status != "waiting_human":
        raise TeamDomainError("execution_resume_conflict", "Execution is not waiting for a human")
    # member 不传：agent 求助答复后原 agent 继续执行，牌不换
    return transition_execution(execution=ex, target="running", event_id=event_id)


def cancel_execution(*, execution: WorkItemExecution, event_id: str = "") -> WorkItemExecution:
    """取消执行（非终态）：置 cancelled + 作废待审批 + outbox engine.cancel。

    调用方：手动取消端点、审批驳回/终止选项（等价旧链 reject terminal 语义——
    答复不是恢复执行而是终止它）。
    """
    from .models import BusinessApproval
    if execution.business_status in TERMINAL_STATUSES:
        raise TeamDomainError("execution_already_terminal", "Execution already terminal")
    # 12-04 并发收口：取消与主转移同款乐观锁 CAS——此前是无条件 save()，
    # 与引擎终态并发时会盲覆盖（completed 被改成 cancelled 的丢更新窗口）。
    _now = dj_tz.now()
    updated = WorkItemExecution.objects.filter(
        id=execution.id,
        transition_version=execution.transition_version,  # 版本双条件
        business_status=execution.business_status,
    ).update(
        business_status="cancelled",
        completed_at=_now,
        transition_version=F("transition_version") + 1,
        updated_at=_now,
    )
    if updated != 1:
        raise TeamDomainError("execution_cancel_conflict", "Execution state changed concurrently during cancel")
    execution.refresh_from_db()
    from .models import ExecutionRerun
    execution.reruns.filter(status__in=[ExecutionRerun.Status.PENDING,
                                        ExecutionRerun.Status.CLEARING]).update(
        status=ExecutionRerun.Status.CANCELLED, completed_at=_now)
    # 状态投影（2026-11-05 修）：取消也要打标——漏掉会让卡停在取消前的状态
    # （如 Waiting Confirmation），看板上成为可自由拖动的「假活跃」脏卡
    from .issue_state_sync import sync_issue_state
    sync_issue_state(issue=execution.issue, business_status="cancelled", execution=execution,
                    event_id=event_id or "cancel")
    # 收口所有仍在活动态的节点：人工等待同样不是终态，漏掉会让已取消执行
    # 的侧边栏继续显示“某节点·等待确认”。
    from .node_runtime import NodeRuntimeRecord
    execution.node_records.filter(
        status__in=[NodeRuntimeRecord.Status.RUNNING, NodeRuntimeRecord.Status.RETRYING,
                    NodeRuntimeRecord.Status.WAITING_HUMAN],
    ).update(status=NodeRuntimeRecord.Status.CANCELLED)
    # 活动子卡随父执行一起收口（§8.2）；已完成的子卡保持不动。
    from .child_issues import sync_child_issues
    sync_child_issues(execution, event_id or "cancel")
    # 作废待审批（收件箱不残留已取消执行的待办）+ 回收未认领挂载附件（C7）
    for stale in execution.approvals.filter(result=BusinessApproval.Result.PENDING):
        stale.result = BusinessApproval.Result.CANCELLED
        stale.reason = "执行已取消"
        stale.answered_at = dj_tz.now()
        stale.save(update_fields=["result", "reason", "answered_at"])
        from .execution_context import reclaim_approval_assets
        reclaim_approval_assets(stale)
    payload = {"executionId": execution.id}
    from .tasks import defer_command, execution_lock
    defer_command(
        idempotency_key=f"cancel:{execution.id}",
        task_name="orchestration.engine_cancel",
        payload=payload, lock=execution_lock(execution.id))
    return execution


def on_engine_terminal(*, execution_id: str, event_id: str, engine_status: str) -> WorkItemExecution:
    """调用点 5：引擎终态结算（success/failed/cancelled 映射）。

    终态统一作废该执行的全部 pending 审批——等价旧链
    cancel_pending_agent_human_requests_for_agent_run 在 5 处终态路径的守卫
    （执行终结 ⇔ 无 pending 审批，收件箱不残留）。
    """
    target = ENGINE_TERMINAL_MAP.get(engine_status)
    if target is None:
        raise TeamDomainError("engine_status_unknown", f"Unknown engine terminal status: {engine_status}")
    ex = _load_active(execution_id)
    from .reruns import active_rerun
    if active_rerun(ex) is not None:
        # clear 会重新激活 run；ready 前的旧成功/失败不得提前结算业务执行。
        return ex
    # clear 已 ready 后，旧 DAG 的终态事件仍可能迟到。手动重试的目标节点已经
    # 重新进入活动态时，这条终态属于重试前快照，不能把恢复中的执行再次结算。
    from .node_runtime import NodeRuntimeRecord
    manual = ex.reruns.filter(kind="manual_retry").order_by("-created_at").first()
    if manual and ex.node_records.filter(
            node_key=manual.target_node_key,
            status__in=[NodeRuntimeRecord.Status.PENDING, NodeRuntimeRecord.Status.RUNNING,
                        NodeRuntimeRecord.Status.RETRYING, NodeRuntimeRecord.Status.WAITING_HUMAN],
    ).exists():
        return ex
    settled = transition_execution(execution=ex, target=target, event_id=event_id)
    # 终局统一收口活动节点（含 waiting_human）：Airflow sensor 不会立即
    # 感知执行已终局，残留活动态会让叙事流和侧边栏继续显示执行/等待中。
    from .node_runtime import NodeRuntimeRecord
    settled.node_records.filter(
        status__in=[NodeRuntimeRecord.Status.RUNNING, NodeRuntimeRecord.Status.RETRYING,
                    NodeRuntimeRecord.Status.WAITING_HUMAN],
    ).update(status=NodeRuntimeRecord.Status.CANCELLED)
    # 子卡随所属节点收口：没收口的子卡跟随执行的终态。
    from .child_issues import sync_child_issues
    sync_child_issues(settled, event_id)
    # C5 补口（2026-11-17）：agent 失败耗尽后由对账收终态的路径不经过
    # DagNodeFailView——失败原因上卡片改在终态收口统一触发（按最近
    # FAILED 节点的 error 文本，幂等标记防重）
    if target == "failed":
        try:
            from .execution_context import comment_failure
            node = settled.node_records.filter(
                status=NodeRuntimeRecord.Status.FAILED).order_by("-updated_at").first()
            if node is not None:
                comment_failure(execution=settled, node_key=node.node_key,
                                result=node.result)
        except Exception:
            pass  # 投影非事实源：静默降级
    from .models import BusinessApproval
    from django.utils import timezone as dj_tz
    # 作废待审批 + 回收其未认领挂载附件（C7：执行终结 ⇔ 无 pending 审批 ⇔ 无残留附件）
    for stale in BusinessApproval.objects.filter(
            execution=settled, result=BusinessApproval.Result.PENDING):
        stale.result = (BusinessApproval.Result.CANCELLED if target in ("failed", "cancelled")
                        else BusinessApproval.Result.SUPERSEDED)
        stale.reason = "执行已终结"
        stale.answered_at = dj_tz.now()
        stale.save(update_fields=["result", "reason", "answered_at"])
        from .execution_context import reclaim_approval_assets
        reclaim_approval_assets(stale)
    return settled


def on_reconcile_stale(*, execution_id: str, event_id: str) -> WorkItemExecution:
    """调用点 6/7：陈旧排队对账 → queued→failed（fail-closed 可定位）。"""
    ex = _load_active(execution_id)
    if ex.business_status != "queued":
        raise TeamDomainError("execution_reconcile_skipped", "Execution is not queued")
    return transition_execution(execution=ex, target="failed", event_id=event_id)


# ---------------------------------------------------------------- inbox 消费（幂等入口）


EVENT_HANDLERS = {
    "engine.started": lambda p: on_engine_started(**p),
    "engine.human_handoff": lambda p: on_human_handoff(**p),
    "engine.human_resume": lambda p: on_human_resume(**p),
    "engine.agent_ask": lambda p: on_agent_ask(**p),
    "engine.terminal": lambda p: on_engine_terminal(**p),
    "engine.reconcile_stale": lambda p: on_reconcile_stale(**p),
}


def process_event(*, external_event_id: str, event_type: str, payload: dict) -> dict:
    """幂等消费：external_event_id 已处理 → skipped；未知类型 → rejected。"""
    if event_type not in EVENT_HANDLERS:
        return {"status": "rejected", "reason": "unknown_event_type"}
    with transaction.atomic():
        _, created = OrchestrationInbox.objects.get_or_create(
            external_event_id=external_event_id, defaults={"event_type": event_type, "payload": payload}
        )
        if not created:
            return {"status": "skipped", "reason": "duplicate"}
        execution_id = payload.get("executionId") or payload.get("execution_id", "")
        event_id = external_event_id  # last_event_id 幂等锚 = 外部事件 id
        kwargs = {"execution_id": execution_id, "event_id": event_id}
        for k in ("engine_run_ref", "member", "engine_status", "question", "options", "freeText"):
            if k in payload:
                kwargs["free_text" if k == "freeText" else k] = payload[k]
        # 人工交接事件带节点 key（缺省 "human"）
        if "nodeKey" in payload:
            kwargs["node_ref"] = payload["nodeKey"]
        try:
            execution = EVENT_HANDLERS[event_type](kwargs)
        except Exception:
            raise  # inbox 行已在事务内，失败回滚 → 可重投
        OrchestrationInbox.objects.filter(external_event_id=external_event_id).update(processed_at=dj_tz.now())
        return {"status": "applied", "business_status": execution.business_status, "version": execution.transition_version}


# ---------------------------------------------------------------- 受控启动（校验链清单 §1 启动段）


def _resume_inherit(issue) -> dict | None:
    """断点续跑的继承上下文：上一执行（时间最近）failed 终态时的成功节点与 frozen 版本。"""
    from .models import NodeRuntimeRecord, WorkItemExecution
    previous = WorkItemExecution.objects.filter(issue=issue).order_by("-created_at").first()
    if previous is None or previous.business_status != "failed":
        return None
    version_id = (previous.frozen_context or {}).get("workflowVersionId")
    records = list(previous.node_records.filter(
        Q(status=NodeRuntimeRecord.Status.SUCCESS)
        | Q(result__businessCompletedAt__isnull=False)
    ).order_by("updated_at"))
    return {"version_id": version_id, "records": records} if records and version_id else None


def will_resume_incomplete_run(issue) -> bool:
    """启动这张卡是否会沿用上次失败执行已完成的步骤（界面据此如实说明去向）。"""
    inherit = _resume_inherit(issue)
    if inherit is None:
        return False
    from .models import WorkflowVersion
    return WorkflowVersion.objects.filter(
        id=inherit["version_id"], status=WorkflowVersion.Status.PUBLISHED).exists()


def start_execution(*, issue, binding, user_id, workflow_version_id: str = "", mode: str = "resume",
                    action_request_key: str | None = None, entry_node_key: str | None = None) -> WorkItemExecution:
    """受控启动：校验链 + 冻结上下文 + outbox 启动命令（worker 触发引擎）。

    校验（顺序即暴露顺序）：
    EXECUTION_CONFLICT（已有活跃）→ AGENT_TEAM_INACTIVE → AGENT_TEAM_EMPTY
    → WORKFLOW_VERSION_NOT_PUBLISHED

    断点续跑（12-02 定案，业界 GH Actions re-run failed jobs / Temporal replay
    同构）：mode=resume（默认）且上一执行为 failed 终态时——
    - 版本钉死上一执行 frozen 的 workflowVersionId（重试不重解析绑定当前版本，
      换新流程走已有的卡片切流程入口，GH Actions re-run 用原 commit 同律）
    - 继承上一执行的 SUCCESS 节点记录（含 chosenBranches/prior 产出语义自然成立，
      传感器首 poke 即见 success 跳过；人工审批已通过的不再重问）——
      copy-forward 是地下管道，界面零标注（设计定案：机制词不上界面）
    - 上一执行无成功节点/继承异常 → 自动回退全量（等价 restart，静默）
    mode=restart（显式全量）或首跑：现状语义，不做继承。
    """
    from .models import ProjectTeamBinding, WorkflowVersion, NodeRuntimeRecord
    if action_request_key:
        existing = WorkItemExecution.objects.filter(
            issue=issue, frozen_context__contains={"statusActionKey": action_request_key}).first()
        if existing is not None:
            return existing
    if WorkItemExecution.objects.filter(
        issue=issue,
    ).exclude(business_status__in=list(TERMINAL_STATUSES)).exists():
        raise TeamDomainError("execution_conflict", "Issue already has an active execution")
    if binding.status != ProjectTeamBinding.Status.ACTIVE:
        raise TeamDomainError("project_team_binding_not_found", "No active binding")
    team = binding.team
    if team.status != "active":
        raise TeamDomainError("agent_team_inactive", "Team is not active")
    if not team.members.filter(enabled=True).exists():
        raise TeamDomainError("agent_team_empty", "An active team requires at least one enabled member")
    version = binding.workflow_version
    # 断点续跑的继承上下文：上一执行（时间最近）failed 终态时的成功节点与 frozen 版本
    _inherit = None if (mode != "resume" or workflow_version_id) else _resume_inherit(issue)
    if _inherit is not None:
        # 钉死上一执行版本（重试=原定义，换新流程走卡片切流程入口）
        _pinned = WorkflowVersion.objects.filter(id=_inherit["version_id"]).first()
        if _pinned is not None and _pinned.status == WorkflowVersion.Status.PUBLISHED:
            version = _pinned
        # 版本已非 published（被下架等）：回退绑定当前版本、不做继承（全量语义）
        else:
            _inherit = None
    # 单卡流程覆盖（11-23 确认卡升级）：确认卡选了非绑定流程时按选择执行，
    # 绑定管默认、单卡选择管覆盖；需同项目且已发布（与绑定版本同校验口径）；
    # 显式覆盖优先于 resume 钉版（用户此刻的明确选择是最强意图）
    if workflow_version_id:
        override = WorkflowVersion.objects.filter(
            id=workflow_version_id,
            workflow__project=binding.project,
            status=WorkflowVersion.Status.PUBLISHED,
        ).first()
        if override is None:
            raise TeamDomainError("workflow_version_invalid", "Selected workflow version not found in project or not published")
        version = override
    if version is None:
        # 两步绑定中间态：已绑团队未挂版本（建卡已被 PROJECT_NOT_BOUND 拦，此处 API 兜底）
        raise TeamDomainError("project_team_binding_not_found", "No active binding")
    if version.status != WorkflowVersion.Status.PUBLISHED:
        raise TeamDomainError("workflow_version_not_published", "Workflow version is not published")
    # 成员收敛 §3.2 fail-closed 兜底：名册在绑定后可能漂移（禁用/移除），启动按当前名册复核
    from .services import _validate_version_roster
    _validate_version_roster(version, team)
    # 发布后仍可能有人移走状态职责：启动时再核一次，避免执行起来才发现卡片无处落。
    from .issue_state_sync import missing_state_roles
    _missing_roles = missing_state_roles(binding.project_id)
    if _missing_roles:
        raise TeamDomainError("state_role_missing", "Project status roles are not assigned: " + ", ".join(_missing_roles))
    # 部署预检（错误面设计 §4.2 fail-fast，12-03 事故入口修复）：**只校验当前
    # 流程节点引用的 agent**（每卡流程可不同，团队里其它 agent 未部署不应阻断
    # 本流程）——名册校验已保证引用的 agent 在团队内。当场拦 not_deployed
    # （user_action=admin），不再等执行 33 秒静默失败。网关不可达时
    # missing_deployments 返回 None 降级放行（预检不得成为启动新单点）。
    from .agent_directory import missing_deployments, resolve_agent_names
    _ws_id = str(binding.project.workspace_id)
    _agent_ids = set()
    for node in ((version.definition or {}).get("nodes") or []):
        if node.get("type") in ("ai", "condition") and node.get("expertId"):
            _agent_ids.add(node.get("expertId"))
        dispatch = node.get("dispatch") or {}
        if dispatch.get("expertId"):
            _agent_ids.add(dispatch.get("expertId"))
    _missing = missing_deployments(list(_agent_ids), _ws_id)
    if _missing is None and any(
            node.get("internalRouter") or (node.get("dispatch") or {}).get("internalRouter")
            for node in (version.definition or {}).get("nodes", [])):
        raise TeamDomainError(
            "not_deployed",
            "Platform routing availability could not be verified; retry after the platform connection recovers",
        )
    if _missing:
        _names = resolve_agent_names(_missing, _ws_id)
        raise TeamDomainError(
            "not_deployed",
            "agent(s) without active deployment: "
            + ", ".join(sorted(_names.get(i, i) for i in _missing)))

    frozen = {
        "projectId": str(binding.project_id), "issueId": str(issue.id),
        "teamId": str(team.id), "workflowVersionId": str(version.id),
        "workflowVersionHash": version.content_hash,
        "members": [
            # userId：审批可见性按冻结名册判「团队真人成员」（§3.3）；
            # 存量执行快照缺该字段 → 判定回退当前名册
            {"id": m.id, "kind": m.kind, "agentDefinitionId": m.agent_definition_id,
             "userId": str(m.user_id) if m.user_id else None}
            for m in team.members.filter(enabled=True)
        ],
        "startedBy": str(user_id),
    }
    if action_request_key:
        frozen["statusActionKey"] = action_request_key
    try:
        with transaction.atomic():
            execution = WorkItemExecution.objects.create(
                issue=issue, binding=binding, frozen_context=frozen,
            )
            # copy-forward：继承上一执行成功节点（同事务——执行与继承原子可见，
            # 传感器/时间线首查即得；失败即整体回滚回退全量，下轮重试可重来）。
            # 记录换新执行归属（不 copy 原 id）；attempt 沿用原值——已成功节点
            # 不重跑、时间线照常呈现，界面零标注（设计定案）
            if _inherit is not None:
                for rec in _inherit["records"]:
                    import copy
                    inherited_result = copy.deepcopy(rec.result)
                    if inherited_result.get("dispatch"):
                        # 人工明确续跑开启新的分派失败预算；业务与分派序号不重置。
                        inherited_result["dispatch"]["failureRetries"] = 0
                    NodeRuntimeRecord.objects.create(
                        execution=execution, node_key=rec.node_key,
                        status=rec.status,
                        attempt=rec.attempt, result=inherited_result,
                        human_answer=rec.human_answer, failure_retries=0)
            # 管理员标记的手工入口（状态专项设计 §10）：从这个步骤开始跑。它上游的
            # 步骤记为已跳过——这是管理员显式配置的入口，不是绕过审批；未标记的
            # 步骤永远不能从这里进入。同事务写入，与续跑继承同一机制。
            if entry_node_key:
                from .graph_utils import ancestors
                for skipped in sorted(ancestors(version.definition or {}, entry_node_key)):
                    NodeRuntimeRecord.objects.create(
                        execution=execution, node_key=skipped,
                        status=NodeRuntimeRecord.Status.SUCCESS,
                        result={"skippedByEntry": True, "entry": entry_node_key})
            # 同事务投递（Procrastinate DjangoConnector 共享 Django 连接）——
            # 执行行与启动命令原子提交，等价旧 outbox 同事务写入语义
            from .tasks import defer_command, execution_lock
            defer_command(
                idempotency_key=f"start:{execution.id}",
                task_name="orchestration.engine_start",
                payload={"executionId": execution.id, "workflowVersionId": str(version.id)},
                lock=execution_lock(execution.id))
            return execution
    except Exception as e:
        if "uniq_nonterminal_execution" in str(e):
            raise TeamDomainError("execution_conflict", "Issue already has an active execution")
        raise
