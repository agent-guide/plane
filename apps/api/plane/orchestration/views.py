# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""编排域 API（阶段 2′）——服务层的 HTTP 适配（薄壳）。

设计：路由挂 /api/workspaces/<slug>/orchestration/** 与
/api/workspaces/<slug>/projects/<project_id>/orchestration/**；
认证走 Plane 会话（BaseAPIView IsAuthenticated）；权限谓词由服务层执行
（is_admin 从 WorkspaceMember 角色推导）。
"""

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from plane.app.views.base import BaseAPIView
from plane.db.models.workspace import ROLE_CHOICES, WorkspaceMember
from plane.db.models.project import Project
from plane.db.models.project import ProjectMember
from .permissions import (
    OrchestrationBaseView, WS_MEMBER, WS_ADMIN, PJ_GUEST, PJ_MEMBER, PJ_ADMIN,
)
from plane.db.models.workspace import Workspace

from rest_framework.response import Response

from . import services, workflows
from .issue_activity import child_cards_json
from .issue_status_actions import repair_issue_status
from .answer_content import (
    choice_target, direct_parent_answer_context, valid_answer_attachment_ids, without_asset_references,
)
from .execution_context import answer_attachment_results
from .models import (
    AgentTeam, AgentTeamMember, BusinessApproval, ProjectTeamBinding,
    WorkItemExecution, WorkflowDefinition, WorkflowVersion,
)
from plane.errors import error_payload
from .services import TeamDomainError
from .redo_targets import REDO_ACTIONS

import logging

logger = logging.getLogger("plane.orchestration.views")

User = get_user_model()


def _executor_queue_seconds(record, now) -> int | None:
    queued = record.status in ("running", "retrying") and not record.round_started_at
    return max(0, int((now - record.updated_at).total_seconds())) if queued else None


def _asset_uuid_values(values) -> set[str]:
    import uuid
    valid = set()
    for value in values:
        try:
            valid.add(str(uuid.UUID(str(value))))
        except (ValueError, TypeError, AttributeError):
            continue
    return valid


def _is_workspace_admin(user, slug) -> bool:
    try:
        member = WorkspaceMember.objects.select_related("workspace").get(workspace__slug=slug, member=user)
        admin_value = dict(ROLE_CHOICES).keys() and 20  # Admin=20（ROLE_CHOICES 同表）
        return member.role == admin_value
    except WorkspaceMember.DoesNotExist:
        return False


def _visible_project_ids(user, slug):
    """项目可见性（12-03 越权修复）：工作区管理员 None=全可见；
    否则=用户在该工作区 active 成员的项目 id 集合。团队域端点按此过滤，
    未加入的项目（名称/工作流/执行动态）不再泄露给无权限成员。"""
    if _is_workspace_admin(user, slug):
        return None
    return set(ProjectMember.objects.filter(
        member=user, project__workspace__slug=slug, is_active=True,
    ).values_list("project_id", flat=True))


def _error_response(exc: TeamDomainError):
    """统一错误出口（错误面设计）：信封经 errors.error_payload——码/动作/可重试
    查注册表，error_id 供报障定位；手搓 dict 信封一律禁止。"""
    from plane.errors import error_payload
    return Response(error_payload(exc.code, exc.message), status=exc.status)


def _team_json(team: AgentTeam, with_members: bool = False, user=None, is_admin: bool | None = None,
               agent_names: dict[str, str] | None = None):
    data = {
        "id": team.id, "name": team.name, "objective": team.objective,
        "status": team.status,
        "createdBy": User.objects.filter(id=team.created_by_id)
        .values_list("display_name", flat=True).first(),
        "createdAt": team.created_at.isoformat(), "updatedAt": team.updated_at.isoformat(),
    }
    # 列表卡信号行（与旧系统 agent_team_repository 同语义）：
    # 成员数=enabled；活跃任务=非终态执行；运行中=running 执行。
    # 仅在列表端点 annotate 过 counts 时填充（_team_json 也被无注解的详情复用）。
    if hasattr(team, "member_count"):
        data["memberCount"] = team.member_count
        data["activeTaskCount"] = team.active_task_count
        data["runningRunCount"] = team.running_run_count
    # 管理动作可见性（前端只做展示，安全边界仍在服务层谓词）；
    # user/is_admin 由端点成对传入
    if user is not None and is_admin is not None:
        data["viewerCanManage"] = bool(is_admin) or team.created_by_id == user.id
        data["viewerIsAdmin"] = bool(is_admin)
    if with_members:
        data["members"] = [
            _member_json(m, agent_names) for m in team.members.order_by("sequence", "created_at")]
    return data


def _member_json(m: AgentTeamMember, agent_names: dict[str, str] | None = None):
    names = agent_names or {}
    # 显示名：人类取 Plane 用户名；数字员工经 agwmngr 目录读时聚合（失败回退 None）
    if m.kind == "human":
        display = User.objects.filter(id=m.user_id).values_list("display_name", flat=True).first()
    else:
        display = names.get(m.agent_definition_id)
    return {
        "id": m.id, "kind": m.kind,
        "userId": m.user_id, "agentDefinitionId": m.agent_definition_id,
        "displayName": display,
        "role": m.role, "capabilities": m.capabilities, "sequence": m.sequence,
        "enabled": m.enabled, "updatedAt": m.updated_at.isoformat(),
    }


def _workflow_json(wf: WorkflowDefinition, with_summary: bool = False):
    data = {
        "id": wf.id, "name": wf.name, "description": wf.description,
        "engineKind": wf.engine_kind, "draft": wf.draft,
        "createdAt": wf.created_at.isoformat(), "updatedAt": wf.updated_at.isoformat(),
    }
    if with_summary:
        # 列表卡状态：最新版本状态；currentVersion = 最新已发布版本号
        latest = wf.versions.order_by("-version").first()
        published = wf.versions.filter(
            status=WorkflowVersion.Status.PUBLISHED).order_by("-version").first()
        data["status"] = latest.status if latest else "draft"
        data["currentVersion"] = published.version if published else None
    return data


def _version_json(v: WorkflowVersion):
    return {
        "id": v.id, "version": v.version, "status": v.status,
        "contentHash": v.content_hash, "publishedAt": v.published_at.isoformat() if v.published_at else None,
    }


def _binding_json(b: ProjectTeamBinding):
    return {
        "id": b.id, "projectId": b.project_id, "teamId": b.team_id,
        "workflowVersionId": b.workflow_version_id, "status": b.status,
        "updatedAt": b.updated_at.isoformat(),
    }


def _artifacts_json(execution, node_ref: str | None = None):
    """执行已产出工件列表（预览内容=节点输出正文）。

    侧板工件引用、审批卡「依据」两处共用——审批问句只保留画布配置文案，
    上下文以工件引用呈现，不再把前置节点输出原文注入问句。
    """
    frozen_version_id = (execution.frozen_context or {}).get("workflowVersionId")
    definition = None
    if frozen_version_id:
        from .models import WorkflowVersion
        definition = WorkflowVersion.objects.filter(
            id=frozen_version_id).values_list("definition", flat=True).first()
    if definition is None:
        definition = execution.binding.workflow_version.definition or {}
    node_names = {n.get("key"): (n.get("name") or n.get("key"))
                  for n in ((definition or {}).get("nodes") or [])}
    artifacts = execution.artifacts.order_by("version")
    if node_ref is not None:
        from .graph_utils import ancestors
        allowed_nodes = ancestors(definition or {}, node_ref)
        artifacts = [a for a in artifacts if a.storage_ref.rsplit("/", 1)[-1] in allowed_nodes]
    return [{
        "id": a.id,
        "nodeKey": a.storage_ref.rsplit("/", 1)[-1],
        "name": (node_names.get(a.storage_ref.rsplit("/", 1)[-1]) or a.storage_ref.rsplit("/", 1)[-1]
                 or a.content_hash[:12]),
        "version": a.version, "sizeBytes": None,
        "contentUrl": a.storage_ref,
        # 正文即节点输出（orchestration:// 是逻辑引用非下载 URL——页内直接可看）
        "content": ((execution.node_records.filter(
            node_key=a.storage_ref.rsplit("/", 1)[-1]).first().result or {}).get("output") or "")[:50000],
    } for a in artifacts]


def _approval_visible_q(user):
    from django.db.models import Q
    return Q(candidates__user=user) | Q(candidates__isnull=True)


def _pending_approval_json(a: BusinessApproval, user) -> dict:
    """One pending approval for the card it belongs to: everything needed to answer in place."""
    has_candidates = a.candidates.exists()
    can_answer = (a.candidates.filter(user=user).exists() if has_candidates
                  else ApprovalsEndpoint._user_in_execution_team(user.id, a))
    issue = a.execution.issue
    return {
        **_approval_json(a), "canAnswer": bool(can_answer),
        "taskTitle": issue.name, "issueId": str(issue.id),
        "projectId": str(issue.project_id), "teamId": str(a.execution.binding.team_id),
        "teamName": a.execution.binding.team.name,
    }


def _resolve_redo_target(approval, *, definition: dict, action: str, requested=None):
    """驳回退给谁：显式目标必须是上游可退回的业务步骤，未指定时退给最近的一步。"""
    from .redo_targets import resolve_redo_target, started_step_keys
    return resolve_redo_target(
        definition=definition, node_key=approval.node_ref, action=action, requested=requested,
        started=started_step_keys(approval.execution))


def _redo_targets_json(execution, definition: dict, options: list[dict]) -> list[dict]:
    """可退回的上游步骤，由近到远：这一步是谁做的、是否负责决定下一步、选它之后要重做几步。"""
    from django.contrib.auth import get_user_model
    from .agent_directory import resolve_agent_names
    from .issue_state_sync import approver_user_ids_of
    agent_ids = [str(node.get("expertId")) for node in options if node.get("type") == "ai" and node.get("expertId")]
    agent_names = resolve_agent_names(agent_ids, str(execution.issue.workspace_id)) if agent_ids else {}
    # 人工步骤的负责人：节点上指定的审批人；未指定时取实际处理过这一步的同事。
    human_names: dict[str, str] = {}
    owner_ids: dict[str, list[str]] = {}
    for node in options:
        if node.get("type") != "human_approval":
            continue
        ids = [str(uid) for uid in approver_user_ids_of(node)]
        owner_ids[node["key"]] = ids
    unassigned = [key for key, ids in owner_ids.items() if not ids]
    if unassigned:
        latest_by_node = {}
        for approval in execution.approvals.filter(node_ref__in=unassigned).select_related(
                "answered_by").prefetch_related("candidates__user").order_by("created_at"):
            latest_by_node[approval.node_ref] = approval
        for key, approval in latest_by_node.items():
            people = [approval.answered_by] if approval.answered_by_id else list(approval.candidates.all())
            owner_ids[key] = [str(person.id) for person in people]
            human_names.update({str(person.id): person.display_name or person.email for person in people})
    missing = {uid for ids in owner_ids.values() for uid in ids if uid not in human_names}
    if missing:
        human_names.update({str(user.id): user.display_name or user.email
                            for user in get_user_model().objects.filter(id__in=missing)})
    return [{
        "key": node["key"], "name": node.get("name") or node["key"], "nodeType": node.get("type"),
        "distance": node["distance"], "canRedispatch": node["canRedispatch"],
        "rerunCount": node["rerunCount"],
        "ownerName": ((agent_names.get(str(node.get("expertId"))) or str(node.get("expertId")).rsplit(":", 1)[-1])
                      if node.get("type") == "ai"
                      else "、".join(filter(None, (human_names.get(uid) for uid in owner_ids.get(node["key"], []))))
                      or None),
    } for node in options]


def _redo_choice_error(approval, definition: dict, action: str, options: list[dict], reason: str) -> dict:
    """驳回目标定不下来时的回应：最近的候选（必要时由人选择）和全部可退回的步骤。"""
    from .redo_targets import nearest_for_action
    targets = _redo_targets_json(approval.execution, definition, options)
    if reason == "not_dispatchable":
        return {**error_payload("workflow_node_invalid", "This step cannot decide the next step again"),
                "targets": targets}
    from .redo_targets import started_step_keys
    nearest = nearest_for_action(definition, approval.node_ref, action, started=started_step_keys(approval.execution))
    return {**error_payload("redo_target_required", "Choose which upstream step to redo"),
            "candidates": [{"key": n.get("key"), "name": n.get("name") or n.get("key")} for n in nearest],
            "targets": targets}


def _return_note(a: BusinessApproval, node: dict) -> dict | None:
    """这张确认单为什么重新出现：工作被退回到这一步（return），或上游被退回、
    这一步要在上游完成后重新确认（upstream）。只随待确认的人工确认单出。

    换路后新分支第一次出现的确认单不是「重新打开」，不重复上一次的驳回说明；
    该节点以前执行过或出过确认单、现在因上游重做再次出现时，仍说明重开的原因。
    """
    from .node_runtime import NodeRuntimeRecord
    if a.result != BusinessApproval.Result.PENDING or node.get("type") != "human_approval":
        return None
    record = NodeRuntimeRecord.objects.filter(execution=a.execution, node_key=a.node_ref).first()
    note = (record.result or {}).get("handback") if record else None
    if not note:
        return None
    if note.get("kind") == "upstream":
        has_previous_approval = BusinessApproval.objects.filter(
            execution_id=a.execution_id, node_ref=a.node_ref, in_turn=False).exclude(id=a.id).exists()
        # 未选分支在驳回重跑时也会留下 skipped 历史轮；它从未执行，不算「重新打开」。
        has_previous_round = any(
            item.get("status") != NodeRuntimeRecord.Status.SKIPPED
            for item in (record.attempts or []) if isinstance(item, dict))
        if not (has_previous_round or has_previous_approval):
            return None
    return {key: note.get(key) for key in ("kind", "action", "by", "fromName", "targetName", "reason", "at")}


def _approval_json(a: BusinessApproval):
    """审批列表/详情一体（旧收件箱列表+详情两次取数，新域一次给全）。"""
    e = a.execution
    # 已挂载答复附件（C7）：刷新后面板按此恢复附件列表
    from plane.db.models import FileAsset
    attachments = []
    if a.attachment_ids:
        for asset in FileAsset.objects.filter(id__in=a.attachment_ids):
            attachments.append({
                "id": str(asset.id),
                "name": (asset.attributes or {}).get("name") or asset.asset.name.rsplit("/", 1)[-1],
            })
    from .graph_utils import condition_branch_labels, manual_dispatch_source
    definition = _frozen_definition(e)
    nodes = definition.get("nodes") or []
    node = next((n for n in nodes if n.get("key") == a.node_ref), {})
    is_branch_selection = a.kind == BusinessApproval.Kind.BRANCH_SELECTION
    human_keys = {n.get("key") for n in nodes if n.get("type") == "human_approval"}
    # 人工确认节点配置了分支走向：确认单上固定出现必选的下一步。
    # （human-node-branch-selection-design §3.1）。选项与选择方式取自紧随的
    # 分派节点，不另存一份。
    next_steps = None
    if node.get("type") == "human_approval":
        target = manual_dispatch_source(definition, a.node_ref)
        if target is not None:
            next_steps = {
                "options": [{"label": label, "value": label}
                            for label in condition_branch_labels(definition, target["key"])],
                "selectionMode": (target.get("dispatch") or {}).get("mode")
                or target.get("selectionMode", "single"),
            }
    branch_supplements = []
    for item in (a.branch_supplements or []):
        branch_assets = FileAsset.objects.filter(id__in=(item.get("attachmentIds") or []))
        branch_supplements.append({
            **item,
            "attachments": [{"id": str(asset.id), "name": (asset.attributes or {}).get("name")
                             or asset.asset.name.rsplit("/", 1)[-1]} for asset in branch_assets],
        })
    if node.get("type") == "human_approval":
        reference_ids, context_attachments = direct_parent_answer_context(e, definition, a.node_ref)
    else:
        reference_ids, context_attachments = [], []
    return {
        "id": a.id, "executionId": a.execution_id, "nodeRef": a.node_ref, "kind": a.kind,
        # 这张确认单属于哪一步：确认卡标题写明「等待确认 · 步骤名」。
        "nodeName": node.get("name") or a.node_ref,
        "selectionMode": node.get("selectionMode", "single") if is_branch_selection else "single",
        # 人工决定的分派节点从不调模型，确认单上没有「让系统重新判断」可点。
        "humanDecided": is_branch_selection and bool(node.get("byHuman")),
        "nextSteps": next_steps,
        # 新生成的确认单已存净正文；这里同源清理旧落库数据，老卡也不再露出 file_id。
        "question": without_asset_references(a.question, reference_ids), "options": a.options, "freeText": a.free_text,
        "contextAttachments": context_attachments,
        "branchSupplements": branch_supplements,
        "returnNote": _return_note(a, node),
        "result": a.result, "reason": a.reason,
        "answeredAt": a.answered_at.isoformat() if a.answered_at else None,
        "answeredBy": ({"id": str(a.answered_by_id),
                        "name": a.answered_by.display_name or a.answered_by.email}
                       if a.answered_by_id else None),
        "candidates": [
            {"id": str(c.user_id), "name": c.user.display_name or c.user.email}
            for c in a.candidates.select_related("user").order_by("created_at")
        ],
        "candidateHistory": a.candidate_history or [],
        "createdAt": a.created_at.isoformat(),
        "attachments": attachments,
        # 作答形态依据：人工审批节点纯按钮（通过/驳回无下游资料消费），
        # agent 问询节点允许文字/附件组合补充（C6 边界，11-15 修正）
        # 节点形态按执行冻结快照判定（重绑不改变旧执行/待答卡的按钮形态）
        "humanNode": a.node_ref in human_keys,
        # 画布自定义选项的人工节点：驳回维持「终止」语义（v2 定案）；
        # 默认形态驳回=重做。前端据此区分按钮形态
        "customOptions": node.get("type") == "human_approval" and bool(node.get("options")),
        # 这一步通过前需要确认人补充内容（human-node-branch-selection-design §3.6）
        "contentRequired": node.get("type") == "human_approval" and bool(node.get("freeText")),
        # 消费面（卡片列表/详情头）：团队与工作项上下文
        "teamId": e.binding.team_id, "teamName": e.binding.team.name,
        "projectId": str(e.issue.project_id), "issueId": e.issue_id, "taskTitle": e.issue.name,
        # 审批依据：执行已产出工件（引用式上下文，问句保持简明）
        "contextArtifacts": _artifacts_json(e, a.node_ref),
    }


def _human_step_answer_error(request, approval, *, definition: dict, node: dict, decision: str):
    """人工确认节点作答校验：通过前选方向；驳回至少给说明或附件。

    旧发布快照中的 freeText 仍保留原「通过前补充内容」约束；新发布定义
    不再产生该字段。校验失败不改任何状态。
    """
    if node.get("type") != "human_approval":
        return None
    attached = valid_answer_attachment_ids(
        approval, [str(v) for v in (request.data.get("attachment_ids") or [])])
    has_content = bool(str(request.data.get("reason") or "").strip() or attached)
    if decision == BusinessApproval.Result.REJECTED and not has_content:
        return Response(error_payload("approval_content_required"), status=400)
    if decision != BusinessApproval.Result.APPROVED:
        return None
    if node.get("freeText") and not has_content:
        return Response(error_payload("approval_content_required"), status=400)
    from .graph_utils import manual_dispatch_source
    target = manual_dispatch_source(definition, approval.node_ref)
    if target is not None:
        from .routing_fallback import normalize_selection
        try:
            normalize_selection(
                definition=definition, node_key=target["key"],
                selected=request.data.get("selectedBranches") or [])
        except TeamDomainError as exc:
            return _error_response(exc)
    return None


def _chosen_option(approval, *, node: dict, value) -> dict | None:
    """画布自定义表态选项里被点到的那一项。

    默认的批准/驳回不是自定义选项，没有可记的名称；未知值同样返回 None
    （前端只传确认单上真实存在的选项）。
    """
    if not node.get("options") or not value:
        return None
    return next((o for o in (approval.options or [])
                 if o.get("value") == value or o.get("label") == value), None)


def _reclaim_approval_assets(approval, *, keep_asset_ids=(), additional_asset_ids=()):
    """回收未认领的挂载附件（含本次作答前的方向草稿）。"""
    from .execution_context import reclaim_approval_assets
    reclaim_approval_assets(approval, keep_asset_ids=keep_asset_ids, additional_asset_ids=additional_asset_ids)


# 答复前等发出求助的那一轮封存，最多等这么久。
ASK_SEAL_WAIT_SECONDS = 2.0


def _wait_for_ask_seal(record) -> bool:
    """答复求助前，等发出这张求助单的那一轮彻底结束。

    求助登记成功后系统会结束本轮并落下封存标记（worker._seal_ask_round）；
    标记之前的答复最多等 ASK_SEAL_WAIT_SECONDS。超时照常答复：留痕写入按
    轮次隔离（worker._save_round_trace），旧一轮迟到的写入进不了新一轮。
    返回是否等到了封存。
    """
    import time
    from .models import NodeRuntimeRecord
    deadline = time.monotonic() + ASK_SEAL_WAIT_SECONDS
    while (record.result or {}).get("askSealedAttempt") != record.attempt:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            logger.info("求助的这一轮尚未封存，按既有方式继续答复 node=%s attempt=%s",
                        record.node_key, record.attempt)
            return False
        time.sleep(min(0.05, remaining))
        record = NodeRuntimeRecord.objects.filter(id=record.id).first() or record
    return True


def _reclaim_unlinked(approval, merged_ids, *, additional_asset_ids=()):
    """作答后回收未纳入本次作答的挂载附件（12-08 单一真值：纳入作答的即认领，
    不再投影成评论、不按 comment_id 认领）。"""
    _reclaim_approval_assets(approval, keep_asset_ids={str(i) for i in (merged_ids or [])},
                             additional_asset_ids=additional_asset_ids)


def _discard_branch_supplements(approval):
    """驳回成功后作废旧方向草稿，并回收只被这些草稿挂载的附件。"""
    asset_ids = [str(asset_id) for item in (approval.branch_supplements or [])
                 for asset_id in (item.get("attachmentIds") or [])]
    approval.branch_supplements = []
    approval.save(update_fields=["branch_supplements", "updated_at"])
    if asset_ids:
        _reclaim_approval_assets(
            approval, keep_asset_ids={str(i) for i in (approval.attachment_ids or [])},
            additional_asset_ids=asset_ids)


def _frozen_definition(execution: WorkItemExecution) -> dict:
    """执行冻结的流程定义（版本切换后旧执行仍按其启动版本呈现）。

    实现在 execution_context.frozen_definition（worker/execution 共用）。
    曾有 _upcoming_steps / _node_member_name / 审批 humanNode 判定直接读
    binding 当前版本——重绑后旧执行的「排队中」步骤、执行者、审批按钮
    按新版本算，界面与实际执行的流程错位（2026-11-23 ENTRYAPI-22 实证：
    已完成卡挂出新版本的两个排队节点）。
    """
    from .execution_context import frozen_definition
    return frozen_definition(execution)


def _upcoming_steps(execution: WorkItemExecution) -> list[str]:
    """叙事流未来步骤名（剪枝感知）：定义序中未开始的节点，减去被条件淘汰的分支。

    按冻结快照取定义（重绑不影响旧执行呈现）；终态执行无未来步骤。
    """
    from .execution_context import pruned_node_keys
    from .node_runtime import NodeRuntimeRecord
    from .state_machine import TERMINAL_STATUSES
    if execution.business_status in TERMINAL_STATUSES:
        return []
    definition = _frozen_definition(execution)
    started = set(execution.node_records.values_list("node_key", flat=True))
    from .dispatch_state import choice_map
    choices = choice_map(NodeRuntimeRecord.objects.filter(
        execution=execution, status=NodeRuntimeRecord.Status.SUCCESS))
    pruned = pruned_node_keys(definition, choices) if choices else set()
    return [
        (n.get("name") or n.get("key"))
        for n in (definition.get("nodes") or [])
        if n.get("key") not in started and n.get("key") not in pruned and n.get("type") != "condition"
    ]


def _execution_json(e: WorkItemExecution):
    from .execution_members import active_members_json
    return {
        "id": e.id, "issueId": e.issue_id, "bindingId": e.binding_id,
        "businessStatus": e.business_status,
        "activeMembers": active_members_json(e),
        "engineRunRef": e.engine_run_ref, "version": e.transition_version,
        "completedAt": e.completed_at.isoformat() if e.completed_at else None,
        "updatedAt": e.updated_at.isoformat(),
    }


def _execution_timeline_events(execution: WorkItemExecution, names: dict) -> list[dict]:
    """单次执行的叙事流事件（12-08 执行历史：全历史分段，每段独立重建）。

    与 WorkItemRuntimeEndpoint 原内联逻辑同源，抽成函数供「取消→重跑」的
    全历史循环复用：节点名 / 执行者名 / 成员快照均按**该执行自己的冻结版本**
    解析（版本切换后旧执行仍按其启动版本呈现，不读绑定当前版本）。
    """
    from .state_machine import TERMINAL_STATUSES
    from .node_runtime import rounds_json

    definition = _frozen_definition(execution)
    node_names = {n.get("key"): (n.get("name") or n.get("key"))
                  for n in (definition.get("nodes") or [])}
    definition_nodes = {n.get("key"): n for n in (definition.get("nodes") or [])}
    frozen_members = (execution.frozen_context or {}).get("members") or []
    agent_role_by_def = {
        str(m.get("agentDefinitionId")): names.get(str(m.get("agentDefinitionId")))
        for m in frozen_members if m.get("kind") == "agent"}
    human_ids = {m.get("userId") for m in frozen_members if m.get("kind") == "human" and m.get("userId")}
    human_names = {}
    if human_ids:
        from plane.db.models import User as _User
        human_names = {str(u.id): (u.display_name or u.email) for u in _User.objects.filter(id__in=human_ids)}

    def _node_member_name(node_key: str) -> str | None:
        node = definition_nodes.get(node_key) or {}
        if node.get("type") in ("ai", "condition"):
            return agent_role_by_def.get(str(node.get("expertId") or ""))
        if node.get("type") == "human_approval":
            from .issue_state_sync import approver_user_ids_of
            names = [human_names.get(uid) for uid in approver_user_ids_of(node)]
            return "、".join(n for n in names if n) or None
        return None

    events = [{
        "id": f"start:{execution.id}", "kind": "execution",
        "status": "queued", "memberName": None, "nodeKey": None, "nodeName": None,
        "createdAt": execution.created_at.isoformat(),
    }]
    records = list(execution.node_records.order_by("updated_at"))
    artifact_ids = {str(a.get("file_id")) for record in records
                    for artifact in ([*(record.attempts or []), record.result or {}])
                    for a in (artifact.get("artifacts") or []) if a.get("file_id")}
    from plane.db.models import FileAsset
    artifact_assets = {str(asset.id): asset for asset in FileAsset.objects.filter(id__in=_asset_uuid_values(artifact_ids))}

    def with_urls(artifacts):
        result = []
        for artifact in artifacts or []:
            asset = artifact_assets.get(str(artifact.get("file_id")))
            if asset is None:
                continue
            result.append({**artifact, "name": (asset.attributes or {}).get("name") or artifact.get("name"),
                           "size": (asset.attributes or {}).get("size") or asset.size,
                           "url": asset.asset_url})
        return result

    for n in records:
        is_retrying = n.status == "retrying"
        raw_result = n.result or {}
        normalized_error = raw_result.get("error_normalized") or {}
        error_code = normalized_error.get("code") if isinstance(normalized_error, dict) else None
        error_detail = normalized_error.get("detail") if isinstance(normalized_error, dict) else None
        node_output = raw_result.get("output") or ("" if error_code else raw_result.get("error")) or ""
        member_name = _node_member_name(n.node_key)
        rounds = rounds_json(n, member_name=member_name)
        for round_data in rounds:
            round_data["artifacts"] = with_urls(round_data.get("artifacts"))
        events.append({
            "id": f"node:{n.id}:{n.status}", "kind": "node",
            "status": "running" if is_retrying else n.status, "nodeKey": n.node_key,
            "nodeName": node_names.get(n.node_key, n.node_key),
            "memberName": member_name,
            "createdAt": n.updated_at.isoformat(),
            "output": None if is_retrying else (node_output[:4000] or None),
            "errorCode": None if is_retrying else error_code,
            "errorDetail": None if is_retrying else ((error_detail or "")[:4000] or None),
            "trace": n.trace or None,
            "attempt": n.attempt,
            "rounds": rounds,
            "nodeType": (definition_nodes.get(n.node_key) or {}).get("type"),
            # 流程定义里的先后：进度导航按它排，不按最后更新时间（重跑过的步骤不该跳到最前）。
            "nodeOrder": (definition_nodes.get(n.node_key) or {}).get("order"),
        })
    results_by_key = {n.node_key: (n.result or {}) for n in records}
    for a in execution.approvals.order_by("created_at"):
        # 方向说明以确认单自己的记录为准；旧数据（通过且没留记录）才退回节点当前结果，驳回的单不借用。
        branch_supplements = list(a.branch_supplements or []) or (
            list((results_by_key.get(a.node_ref) or {}).get("branchSupplements") or [])
            if a.result == BusinessApproval.Result.APPROVED else [])
        from plane.db.models import FileAsset as _FA
        answer_asset_ids = list(a.attachment_ids or []) + [
            asset_id for supplement in branch_supplements for asset_id in (supplement.get("attachmentIds") or [])
        ]
        answer_assets = {
            str(asset.id): {
                "id": str(asset.id),
                "name": (asset.attributes or {}).get("name") or asset.asset.name.rsplit("/", 1)[-1],
            }
            for asset in _FA.objects.filter(id__in=answer_asset_ids)
        }
        answer_attachments = [answer_assets[str(asset_id)] for asset_id in (a.attachment_ids or [])
                              if str(asset_id) in answer_assets]
        branch_supplements = [{
            **supplement,
            # 确认单自己的记录存的是 reason，节点记录存的是 output：对外统一两个键都有。
            "output": supplement.get("output") or supplement.get("reason"),
            "attachments": [answer_assets[str(asset_id)] for asset_id in (supplement.get("attachmentIds") or [])
                            if str(asset_id) in answer_assets],
        } for supplement in branch_supplements]
        approval_node = definition_nodes.get(a.node_ref) or {}
        events.append({
            "id": f"approval:{a.id}:{a.result}", "kind": "approval",
            "status": a.result, "nodeKey": a.node_ref,
            "nodeName": node_names.get(a.node_ref, a.node_ref),
            "memberName": _node_member_name(a.node_ref),
            "createdAt": (a.answered_at or a.created_at).isoformat(),
            "output": (a.reason if a.result != "pending" else None),
            "branchSupplements": branch_supplements,
            "inTurn": a.in_turn,
            # 选下一步不是员工发起的求助：时间线按「已确认 + 所选下一步」呈现
            "agentAsk": (approval_node.get("type") in ("ai", "condition")
                         and a.kind != BusinessApproval.Kind.BRANCH_SELECTION
                         and not approval_node.get("byHuman")),
            # 人在这张确认单上选了什么、答了哪个选项：以确认单自己的记录为准。旧数据（通过且
            # 没留记录）才退回节点当前结果；驳回的单绝不借用之后别的确认单的选择。
            "chosenBranches": (a.selected_branches or None) or (
                ((results_by_key.get(a.node_ref) or {}).get("chosenBranches")
                 or ((results_by_key.get(a.node_ref) or {}).get("dispatch") or {}).get("chosenBranches"))
                if a.result == BusinessApproval.Result.APPROVED else None),
            "chosenOption": ((results_by_key.get(a.node_ref) or {}).get("chosenOption")
                             if a.result == BusinessApproval.Result.APPROVED else None),
            # 驳回退回：工作退给了哪一步、要它做什么（过程流里本人的这条话据此说全）
            "returnTarget": a.return_target,
            "answeredById": str(a.answered_by_id) if a.answered_by_id else None,
            "answeredByName": (
                getattr(a.answered_by, "display_name", None)
                or getattr(a.answered_by, "email", None)
            ) if a.answered_by_id else None,
            "attachments": answer_attachments,
        })
    if execution.business_status in TERMINAL_STATUSES and execution.completed_at:
        events.append({
            "id": f"terminal:{execution.id}", "kind": "execution",
            "status": execution.business_status, "memberName": None,
            "nodeKey": None, "nodeName": None,
            "createdAt": execution.completed_at.isoformat(),
        })
    events.sort(key=lambda e: e["createdAt"])
    return events


class TeamsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 成员可自建团队（v1 语义，test_member_cannot_touch 实证）
    def get(self, request, slug):
        from django.db.models import Count, Q
        teams = (
            AgentTeam.objects.filter(workspace__slug=slug)
            .annotate(
                member_count=Count("members", filter=Q(members__enabled=True), distinct=True),
                active_task_count=Count(
                    "project_bindings__executions",
                    filter=~Q(project_bindings__executions__business_status__in=["failed", "completed", "cancelled"]),
                    distinct=True),
                running_run_count=Count(
                    "project_bindings__executions",
                    filter=Q(project_bindings__executions__business_status="running"),
                    distinct=True),
            )
            .order_by("-created_at")
        )
        is_admin = _is_workspace_admin(request.user, slug)
        return Response([_team_json(t, user=request.user, is_admin=is_admin) for t in teams])

    def post(self, request, slug):
        try:
            is_admin = _is_workspace_admin(request.user, slug)
            team = services.create_team(
                workspace_id=Workspace.objects.get(slug=slug).id,
                user_id=request.user.id,
                is_admin=_is_workspace_admin(request.user, slug),
                name=request.data.get("name", ""),
                objective=request.data.get("objective", ""),
            )
            return Response(_team_json(team, user=request.user, is_admin=is_admin), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)
        except Workspace.DoesNotExist:
            return Response({"error": "workspace not found"}, status=404)


class WorkspaceOrchestrationBindingEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)
    """工作区 ↔ 执行平台租户绑定（2026-12-04：创建时填写租户ID+应用凭据）。

    - GET：{tenantId, tokenExpiresAt, updatedAt} 或 null——凭据只写不回显
      （agwmngr 应用凭据初始签发一次性显示的同款纪律）；
    - PUT {tenantId, token, tokenExpiresAt?}：写入前探真（凭据调网关目录，
      401/403/404 当场拒——错租户/错凭据不留静默坏绑定，12-06 hong-dou-shan
      503 根因）。首次绑定仅当「无既有绑定 且 无任何 agent 团队」；既有绑定
      同 tenantId = 凭据轮换（换钥匙≠换房子，豁免不可变）；不同 tenantId
      = 无团队时可改绑（绑错租户的逃生口），有团队 = 409 锁定。
    """

    @staticmethod
    def _probe_tenant(tenant_id: str, token: str):
        """绑定探真（只读，幂等）：凭据调网关一次，验证「租户存在 且 凭据
        属于该租户 且 凭据有效」。

        双端点（凭据两种形态，任一 200 即通过）：
        - consumer/agents：应用令牌（生产绑定形态，直调消费面同款路径）
        - /agents：服务主体令牌（本地/存量绑定形态，与 agent_directory
          名字解析同款路径）
        401 = 令牌无效；404 = 租户不存在或凭据属别的租户（agwmngr 对跨租户
        访问统一 not_found）——归 binding_credentials_rejected，用户动作相同
        （检查租户 ID 与凭据）。网络不可达归 binding_probe_unreachable
        （可重试）。
        """
        import urllib.error
        import urllib.request
        from .platform_connections import _base_url
        # macOS 系统代理（Clash）会拦本地/内网出站——与 agent_directory 同款绕过
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = _base_url()
        paths = (f"/api/platform/v1/tenants/{tenant_id}/consumer/agents?limit=1",
                 f"/api/platform/v1/tenants/{tenant_id}/agents")
        results = []
        for path in paths:
            req = urllib.request.Request(f"{base}{path}",
                                         headers={"Authorization": f"Bearer {token}"})
            try:
                with opener.open(req, timeout=5):
                    return None  # 任一端点 200：租户+凭据组合有效
            except urllib.error.HTTPError as exc:
                results.append(exc.code)
            except (urllib.error.URLError, OSError, TimeoutError):
                return _error_response(TeamDomainError("binding_probe_unreachable"))
        # 两个端点都到了 HTTP 层。任一 401（令牌无效）或 404（租户不存在/
        # 跨租户）= 凭据或租户错误；仅 403 = 令牌类型两端都不被接受
        # （既非有效应用令牌也非有效服务令牌）= 凭据不可用，同拒。
        # 5xx = 网关自身异常，按不可达处理（可重试）。
        if any(code >= 500 for code in results):
            return _error_response(TeamDomainError("binding_probe_unreachable"))
        return _error_response(TeamDomainError("binding_credentials_rejected"))

    def get(self, request, slug):
        binding = getattr(request.workspace, "orchestration_binding", None) \
            if hasattr(request, "workspace") else None
        if binding is None:
            from plane.db.models.workspace import Workspace
            ws = Workspace.objects.filter(slug=slug).first()
            if ws is None:
                return Response({"error": "workspace not found"}, status=404)
            binding = getattr(ws, "orchestration_binding", None)
            if binding is None:
                return Response(None)
        return Response({
            "tenantId": binding.tenant_id,
            "applicationId": binding.application_id,
            "tokenExpiresAt": binding.token_expires_at,
            "updatedAt": binding.updated_at,
        })

    def put(self, request, slug):
        from plane.db.models.workspace import Workspace
        from .models import AgentTeam, WorkspaceOrchestrationBinding
        from .platform_connections import invalidate_cache, write_binding_token
        ws = Workspace.objects.filter(slug=slug).first()
        if ws is None:
            return Response({"error": "workspace not found"}, status=404)
        tenant_id = str(request.data.get("tenantId") or "").strip()
        token = str(request.data.get("token") or "").strip()
        application_id = str(request.data.get("applicationId") or "").strip()
        if not tenant_id or not application_id:
            return Response(error_payload("binding_fields_required"), status=400)
        expires_raw = str(request.data.get("tokenExpiresAt") or "").strip() or None

        binding = WorkspaceOrchestrationBinding.objects.filter(workspace=ws).first()
        if binding is not None and binding.tenant_id != tenant_id:
            # 改绑逃生口：无团队 = 允许（绑错租户可自救）；有团队 = 锁定
            if AgentTeam.objects.filter(workspace=ws).exists():
                return Response(error_payload("binding_immutable"), status=409)
        # 凭据：新建必填；已有绑定且同租户时可不传（仅改 applicationId，复用既有
        # token）；改绑必须传（新租户凭据）
        if not token and (binding is None or binding.tenant_id != tenant_id):
            return Response(error_payload("binding_fields_required"), status=400)
        # 写入前探真（12-06 定案：错凭据当场拒，不静默落库）；复用既有 token 的
        # applicationId-only 更新无需重探（凭据未变）
        if token:
            rejected = self._probe_tenant(tenant_id, token)
            if rejected is not None:
                return rejected
        if binding is not None:
            # 同租户：凭据轮换豁免；改绑（无团队逃生口）：连租户一起换
            binding.tenant_id = tenant_id
            if token:
                write_binding_token(binding, token)
            binding.application_id = application_id
            if expires_raw:
                from django.utils.dateparse import parse_datetime
                parsed = parse_datetime(expires_raw)
                if parsed is None:
                    return Response(error_payload("binding_bad_expiry"), status=400)
                binding.token_expires_at = parsed
            binding.save(update_fields=["tenant_id", "token_encrypted", "application_id",
                                        "token_expires_at", "updated_at"])
            invalidate_cache(str(ws.id))
            return Response({"tenantId": tenant_id, "rotated": True})
        if AgentTeam.objects.filter(workspace=ws).exists():
            return Response(error_payload("binding_locked_by_teams"), status=409)
        from django.utils.dateparse import parse_datetime
        parsed = parse_datetime(expires_raw) if expires_raw else None
        if expires_raw and parsed is None:
            return Response(error_payload("binding_bad_expiry"), status=400)
        binding = WorkspaceOrchestrationBinding(
            workspace=ws, tenant_id=tenant_id, application_id=application_id,
            token_expires_at=parsed, created_by=request.user)
        write_binding_token(binding, token)
        binding.save()
        invalidate_cache(str(ws.id))
        return Response({"tenantId": tenant_id}, status=201)



class TeamAgentCatalogEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """加成员候选：租户 agent 目录（经 agwmngr 读时聚合；不可达返回 503 语义空列表）。"""

    def get(self, request, slug):
        from .agent_directory import list_catalog
        from plane.db.models.workspace import Workspace
        ws = Workspace.objects.filter(slug=slug).values_list("id", flat=True).first()
        catalog = list_catalog(str(ws) if ws else None)
        if catalog is None:
            return Response(error_payload("agent_catalog_unavailable", "agent catalog unavailable"), status=503)
        return Response(catalog)


class TeamQuotaEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """配额提示（新建弹层预取）：管理员 bypass，普通成员数自己非归档团队。"""

    def get(self, request, slug):
        is_admin = _is_workspace_admin(request.user, slug)
        quota = services._quota()
        owned = AgentTeam.objects.filter(
            workspace__slug=slug, created_by=request.user
        ).exclude(status=AgentTeam.Status.ARCHIVED).count()
        return Response({
            "applies": not is_admin,
            "quota": quota,
            "owned": owned,
            "remaining": max(quota - owned, 0) if not is_admin else None,
        })


def _agent_names_for(team: AgentTeam) -> dict[str, str]:
    """团队的数字成员定义名（一次批量查询，读时聚合）。"""
    from .agent_directory import resolve_agent_names
    ids = team.members.filter(kind=AgentTeamMember.Kind.AGENT).values_list("agent_definition_id", flat=True)
    return resolve_agent_names(ids, str(team.workspace_id))


class TeamDetailEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    def _get(self, slug, team_id) -> AgentTeam | None:
        return AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()

    def get(self, request, slug, team_id):
        team = self._get(slug, team_id)
        if not team:
            return Response({"error": "not found"}, status=404)
        return Response(_team_json(
            team, with_members=True, user=request.user,
            is_admin=_is_workspace_admin(request.user, slug),
            agent_names=_agent_names_for(team)))

    def patch(self, request, slug, team_id):
        team = self._get(slug, team_id)
        if not team:
            return Response({"error": "not found"}, status=404)
        try:
            services.update_team(
                team=team, user_id=request.user.id,
                is_admin=_is_workspace_admin(request.user, slug),
                name=request.data.get("name"), objective=request.data.get("objective"),
            )
            return Response(_team_json(team))
        except TeamDomainError as exc:
            return _error_response(exc)


class TeamLifecycleEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_ADMIN, WS_ADMIN)  # 授权声明（default-deny 基类）
    """activate / archive（动作路由）。"""

    def post(self, request, slug, team_id, action):
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        if not team:
            return Response({"error": "not found"}, status=404)
        is_admin = _is_workspace_admin(request.user, slug)
        try:
            if action == "activate":
                services.activate_team(team=team, user_id=request.user.id, is_admin=is_admin)
            elif action == "archive":
                services.archive_team(team=team, is_admin=is_admin)
            else:
                return Response({"error": "unknown action"}, status=400)
            return Response(_team_json(team, user=request.user, is_admin=is_admin))
        except TeamDomainError as exc:
            return _error_response(exc)


class TeamMembersEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    def get(self, request, slug, team_id):
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        if not team:
            return Response({"error": "not found"}, status=404)
        names = _agent_names_for(team)
        return Response([_member_json(m, names) for m in team.members.order_by("sequence", "created_at")])

    def post(self, request, slug, team_id):
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        if not team:
            return Response({"error": "not found"}, status=404)
        try:
            member = services.add_member(
                team=team, user_id=request.user.id,
                is_admin=_is_workspace_admin(request.user, slug),
                kind=request.data.get("kind", "human"), role=request.data.get("role", ""),
                user_ref=request.data.get("userId"),
                agent_definition_id=request.data.get("agentDefinitionId", ""),
                capabilities=request.data.get("capabilities", []),
                sequence=int(request.data.get("sequence", 1)),
            )
            # 建成员响应同样聚合目录名（前端即时展示不显示空名）
            return Response(_member_json(member, _agent_names_for(team) if member.kind == "agent" else None), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)


class TeamMemberDetailEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    def get(self, request, slug, team_id, member_id):
        """成员简介（12-12 §7.3 菜单化落点）：成员基础信息 + 所属团队列表；
        数字员工附 agwmngr 聚合（当前状态/工具清单摘要），降级语义不抛。"""
        from .agent_directory import agent_profile
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        member = AgentTeamMember.objects.filter(team=team, id=member_id).first() if team else None
        if not member:
            return Response({"error": "not found"}, status=404)
        names = _agent_names_for(team)
        base = _member_json(member, names)
        # 所属团队：同 user（human）/ 同 definition（agent）在本工作区全部团队
        if member.kind == "human":
            siblings = AgentTeamMember.objects.filter(
                team__workspace__slug=slug, kind="human", user_id=member.user_id,
            ).select_related("team")
        else:
            siblings = AgentTeamMember.objects.filter(
                team__workspace__slug=slug, kind="agent",
                agent_definition_id=member.agent_definition_id,
            ).select_related("team")
        base["teams"] = [
            {"id": str(sm.team_id), "name": sm.team.name, "status": sm.team.status}
            for sm in siblings if sm.team_id != team.id
        ]
        if member.kind == "agent" and member.agent_definition_id:
            profile = agent_profile(member.agent_definition_id, str(team.workspace_id))
            if profile:
                base["agent"] = profile
        else:
            user = User.objects.filter(id=member.user_id).first()
            if user:
                base["user"] = {
                    "email": user.email,
                    "displayName": user.display_name,
                    "joinedAt": user.date_joined.isoformat(),
                }
        return Response(base)

    def patch(self, request, slug, team_id, member_id):
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        member = AgentTeamMember.objects.filter(team=team, id=member_id).first() if team else None
        if not member:
            return Response({"error": "not found"}, status=404)
        try:
            services.update_member(
                team=team, member=member, user_id=request.user.id,
                is_admin=_is_workspace_admin(request.user, slug),
                role=request.data.get("role"), capabilities=request.data.get("capabilities"),
                sequence=int(request.data["sequence"]) if request.data.get("sequence") else None,
                enabled=request.data.get("enabled"),
            )
            return Response(_member_json(member))
        except TeamDomainError as exc:
            return _error_response(exc)

    def delete(self, request, slug, team_id, member_id):
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        member = AgentTeamMember.objects.filter(team=team, id=member_id).first() if team else None
        if not member:
            return Response({"error": "not found"}, status=404)
        try:
            services.remove_member(team=team, member=member, user_id=request.user.id,
                                   is_admin=_is_workspace_admin(request.user, slug))
            return Response(status=204)
        except TeamDomainError as exc:
            return _error_response(exc)


class TeamProjectsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    """团队详情页「关联项目」：绑定全量返回（测试环境量级个位数，不分页）。"""

    def get(self, request, slug, team_id):
        bindings = ProjectTeamBinding.objects.filter(
            team__workspace__slug=slug, team_id=team_id,
        ).select_related("project", "workflow_version", "workflow_version__workflow").order_by("-created_at")
        # 越权修复（12-03）：只返回请求用户可见项目（管理员全量）
        visible = _visible_project_ids(request.user, slug)
        if visible is not None:
            bindings = bindings.filter(project_id__in=visible)
        return Response([{
            "projectId": b.id,
            "externalProjectId": str(b.project_id),
            "projectName": b.project.name,
            "workflowName": b.workflow_version.workflow.name if b.workflow_version else None,
            "workflowVersion": b.workflow_version.version if b.workflow_version else None,
            "status": b.status,
        } for b in bindings])


class TeamShareableIssuesEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    """团队可分享卡列表（贴回卡片弹层数据源，2026-11-18）。

    - 范围：团队绑定项目下的**全部**卡（含终态——评论留痕不限对象状态，
      执行中的卡仅是「贴上去会被员工自取」的加成，非准入门槛）
    - 搜索：`?q=` 后端检索（卡名/项目名/负责人，icontains）；无 q 返回最近 50 张
    - 字段：卡名 / 项目名 / 执行状态（进行中/排队/已完成/失败/取消/未执行）/
      负责人（最近执行的当前成员，human 取显示名、agent 走目录名）
    """

    def get(self, request, slug, team_id):
        from django.db.models import Q, OuterRef, Subquery
        from plane.db.models.issue import Issue
        from .models import WorkItemExecution
        from .agent_directory import resolve_agent_names

        project_ids = ProjectTeamBinding.objects.filter(
            team__workspace__slug=slug, team_id=team_id,
        ).values_list("project_id", flat=True)
        # 越权修复（12-03）：贴卡弹层同样按用户项目可见性过滤
        visible = _visible_project_ids(request.user, slug)
        if visible is not None:
            project_ids = [pid for pid in project_ids if pid in visible]

        issues = Issue.objects.filter(project_id__in=list(project_ids))
        q = (request.GET.get("q") or "").strip()
        if q:
            issues = issues.filter(
                Q(name__icontains=q)
                | Q(project__name__icontains=q)
                | Q(assignees__display_name__icontains=q)
            ).distinct()
        # 每 issue 最近一条执行（决定执行状态与负责人）
        latest_execution = WorkItemExecution.objects.filter(
            issue_id=OuterRef("pk")
        ).order_by("-created_at").values("id")[:1]
        issues = issues.annotate(
            latest_execution_id=Subquery(latest_execution)
        ).select_related("project", "state").prefetch_related("assignees").order_by("-updated_at", "-id")

        # 游标分页（keyset：按 -updated_at,-id 排序，游标=上一页末条的 updated_at|id）
        limit = min(int(request.GET.get("limit") or 20), 50)
        cursor = (request.GET.get("cursor") or "").strip()
        if cursor:
            try:
                cur_updated, cur_id = cursor.split("|", 1)
            except ValueError:
                cur_updated, cur_id = cursor, ""
            from django.utils.dateparse import parse_datetime
            cur_dt = parse_datetime(cur_updated)
            if cur_dt is not None:
                issues = issues.filter(
                    Q(updated_at__lt=cur_dt) | Q(updated_at=cur_dt, id__lt=cur_id)
                )
        page = list(issues[: limit + 1])
        has_more = len(page) > limit
        result = page[:limit]
        next_cursor = ""
        if has_more and result:
            last = result[-1]
            next_cursor = f"{last.updated_at.isoformat()}|{last.id}"

        # 批量取执行；活跃成员按节点派生。
        from .execution_members import active_members_json_many
        exec_map = {
            e.issue_id: e for e in WorkItemExecution.objects.filter(
                id__in=[i.latest_execution_id for i in result if i.latest_execution_id]
            ).select_related("issue", "binding__team")
        }
        member_map = active_members_json_many(exec_map.values())

        items = []
        for issue in result:
            ex = exec_map.get(issue.id)
            member_names = [m["name"] for m in member_map.get(str(ex.id), [])] if ex else []
            items.append({
                "issueId": str(issue.id),
                "taskName": issue.name,
                "sequenceId": issue.sequence_id,
                "projectIdentifier": issue.project.identifier,
                "externalProjectId": str(issue.project_id),
                "externalItemId": str(issue.id),
                # 工作项状态（与工作项列表显示同源：名+色徽章，StateGroupIcon 消费）
                "stateName": issue.state.name if issue.state_id else None,
                "stateColor": issue.state.color if issue.state_id else None,
                "stateGroup": issue.state.group if issue.state_id else None,
                "projectName": issue.project.name,
                "activeMemberNames": member_names,
                # 执行状态（贴回卡片的「执行中自取」加成徽标）
                "controlStatus": ex.business_status if ex else None,
            })
        return Response({"items": items, "nextCursor": next_cursor, "hasMore": has_more})


class TeamActiveTasksEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    """团队详情页「进行中工作项」：本团队绑定下的非终态执行。

    字段对齐旧 AgentTeamActiveTask 消费面（taskBindingId 作 key、
    external* 供 Plane 路由跳转、controlStatus 即 business_status）。
    """

    def get(self, request, slug, team_id):
        from .state_machine import TERMINAL_STATUSES
        executions = WorkItemExecution.objects.filter(
            binding__team__workspace__slug=slug, binding__team_id=team_id,
        ).exclude(business_status__in=list(TERMINAL_STATUSES))
        # 越权修复（12-03）：只返回请求用户可见项目的执行动态
        visible = _visible_project_ids(request.user, slug)
        if visible is not None:
            executions = executions.filter(binding__project_id__in=visible).select_related(
            "issue", "issue__project", "binding__team",
        ).order_by("-updated_at")
        from .execution_members import active_members_json_many
        member_map = active_members_json_many(executions)
        items = []
        for e in executions:
            member_names = [m["name"] for m in member_map[str(e.id)]]
            items.append({
                "taskBindingId": e.id,
                "issueId": e.issue_id,
                "externalProjectId": str(e.issue.project_id),
                "externalItemId": str(e.issue_id),
                "taskName": e.issue.name,
                "controlStatus": e.business_status,
                # 工作项状态（与工作项列表显示同源：名+色徽章）
                "stateName": e.issue.state.name if e.issue.state_id else None,
                "stateColor": e.issue.state.color if e.issue.state_id else None,
                "stateGroup": e.issue.state.group if e.issue.state_id else None,
                "projectName": e.issue.project.name,
                "activeMemberNames": member_names,
                "updatedAt": e.updated_at.isoformat(),
            })
        return Response(items)



class TeamMemberWorkloadEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_ADMIN)  # 授权声明（default-deny 基类）
    """团队概览「成员工作量」视图（agent-teams-ui-redesign 2026-12-12 §7.3/
    visual-quality §7.5）：本团队绑定下各成员的在办/完成计数与最近活动——
    替代团队页 Active work items 表格（工作项归项目维度，团队页归成员
    维度，12-12 UI 改版定案）。

    归因口径（数据实态：执行完成时 current_member 被摘牌置空，不能按
    current_member 归因完成）：
    - agent 成员：按流程定义的节点归属（节点 expertId → 团队内同
      agent_definition_id 的成员）统计节点 success/进行中；
    - 人类成员：按 BusinessApproval.answered_by 统计审批处理数；
    - 列表覆盖团队全员（含零工作量成员，供「每人干了多少工作」完整
      视图）；按总工作量降序。
    """

    def get(self, request, slug, team_id):
        from .execution_context import frozen_definition
        from .node_runtime import NodeRuntimeRecord
        team = AgentTeam.objects.filter(workspace__slug=slug, id=team_id).first()
        if not team:
            return Response({"error": "not found"}, status=404)
        names = _agent_names_for(team)
        visible = _visible_project_ids(request.user, slug)
        team_bindings = ProjectTeamBinding.objects.filter(
            team_id=team_id, status=ProjectTeamBinding.Status.ACTIVE)
        executions = WorkItemExecution.objects.filter(binding__in=team_bindings)
        if visible is not None:
            executions = executions.filter(binding__project_id__in=visible)
        exec_ids = list(executions.values_list("id", flat=True))

        # 节点→成员归属：逐执行取冻结定义（同 workflow_version 复用缓存）
        node_owner: dict = {}  # (execution_id, node_key) → member
        def_cache: dict = {}
        members_list = list(team.members.all())
        for e in executions.select_related("binding__workflow_version"):
            key = str(e.binding.workflow_version_id)
            if key not in def_cache:
                def_cache[key] = frozen_definition(e)
            for nd in (def_cache[key].get("nodes") or []):
                expert = str(nd.get("expertId") or "")
                if not expert:
                    continue
                m = next((mm for mm in members_list
                          if mm.kind == "agent" and mm.agent_definition_id == expert), None)
                if m is not None:
                    node_owner[(str(e.id), str(nd.get("key")))] = m

        # 聚合：节点记录（agent 成员）+ 审批（人类成员）
        agg: dict = {}

        def entry_for(m):
            return agg.setdefault(str(m.id), {
                "member": m, "inProgress": 0, "completed": 0, "lastActiveAt": None,
            })

        def touch(entry, when):
            if when is None:
                return
            if entry["lastActiveAt"] is None or when > entry["lastActiveAt"]:
                entry["lastActiveAt"] = when

        node_records = NodeRuntimeRecord.objects.filter(execution_id__in=exec_ids)
        for n in node_records:
            owner = node_owner.get((str(n.execution_id), n.node_key))
            if owner is None:
                continue
            entry = entry_for(owner)
            if n.status == "success":
                entry["completed"] += 1
            elif n.status in ("running", "retrying"):
                entry["inProgress"] += 1
            touch(entry, n.updated_at)

        # 人类成员：审批处理（approved/rejected 且 answered_by=本人）
        approvals = BusinessApproval.objects.filter(
            execution_id__in=exec_ids,
            result__in=[BusinessApproval.Result.APPROVED, BusinessApproval.Result.REJECTED],
            answered_by__isnull=False,
        ).select_related("answered_by")
        human_by_user = {m.user_id: m for m in members_list
                         if m.kind == "human" and m.user_id}
        for a in approvals:
            m = human_by_user.get(a.answered_by_id)
            if m is None:
                continue
            entry = entry_for(m)
            entry["completed"] += 1
            touch(entry, a.answered_at)

        items = []
        for m in members_list:
            entry = agg.get(str(m.id))
            if m.kind == "human":
                name = m.user.display_name if m.user else None
            else:
                # 兜底链与成员页同序：解析名 → 角色（团队成员页同理）→ id 尾段，
                # 绝不让裸 id/i18n 键名裸奔到界面（12-12 本地栈实证）
                name = (names.get(m.agent_definition_id)
                        or m.role
                        or (m.agent_definition_id.rsplit(":", 1)[-1]
                            if m.agent_definition_id else "")
                        or None)
            items.append({
                "memberId": str(m.id),
                "kind": m.kind,
                "name": name,
                "inProgress": entry["inProgress"] if entry else 0,
                "completed": entry["completed"] if entry else 0,
                "lastActiveAt": (entry["lastActiveAt"].isoformat()
                                 if entry and entry["lastActiveAt"] else None),
            })
        items.sort(key=lambda x: (-(x["inProgress"] + x["completed"]),
                                  x["name"] or ""))
        return Response(items)


class ProjectWorkflowsEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_MEMBER)  # 授权声明（default-deny 基类）
    def get(self, request, slug, project_id):
        wfs = WorkflowDefinition.objects.filter(project__workspace__slug=slug, project_id=project_id)
        return Response([_workflow_json(wf, with_summary=True) for wf in wfs])

    def post(self, request, slug, project_id):
        project = Project.objects.filter(workspace__slug=slug, id=project_id).first()
        if not project:
            return Response({"error": "not found"}, status=404)
        # 成员收敛 §3.2 建流程闸门：先绑团队才能编流程（成员选择以绑定团队为范围）
        if not ProjectTeamBinding.objects.filter(
                project_id=project_id, status=ProjectTeamBinding.Status.ACTIVE).exists():
            return Response(error_payload("project_not_bound", "Project has no active team binding. Assign a team before creating workflows."), status=409)
        try:
            wf = workflows.create_workflow(
                project=project, user_id=request.user.id,
                name=request.data.get("name", ""), description=request.data.get("description", ""),
            )
            return Response(_workflow_json(wf), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)


class ProjectWorkflowDetailEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_MEMBER)  # 授权声明（default-deny 基类）
    def _get(self, slug, project_id, workflow_id):
        return WorkflowDefinition.objects.filter(
            project__workspace__slug=slug, project_id=project_id, id=workflow_id).first()

    def get(self, request, slug, project_id, workflow_id):
        wf = self._get(slug, project_id, workflow_id)
        if not wf:
            return Response({"error": "not found"}, status=404)
        versions = [_version_json(v) for v in wf.versions.order_by("-version")]
        return Response({**_workflow_json(wf), "versions": versions})

    def post(self, request, slug, project_id, workflow_id):
        wf = self._get(slug, project_id, workflow_id)
        if not wf:
            return Response({"error": "not found"}, status=404)
        execution = None
        execution_id = str(request.data.get("executionId") or "")
        if execution_id:
            execution = WorkItemExecution.objects.filter(
                id=execution_id, binding__project_id=project_id,
                binding__workflow_version__workflow=wf,
            ).first()
            if execution is None:
                return Response({"error": "not found"}, status=404)
        try:
            from .dispatch_preview import build_dispatch_preview
            return Response(build_dispatch_preview(
                workflow=wf, node_id=str(request.data.get("nodeId") or ""),
                sample=str(request.data.get("sample") or ""), execution=execution,
            ))
        except TeamDomainError as exc:
            return _error_response(exc)

    def patch(self, request, slug, project_id, workflow_id):
        wf = self._get(slug, project_id, workflow_id)
        if not wf:
            return Response({"error": "not found"}, status=404)
        try:
            if "draft" in request.data:
                workflows.update_draft(workflow=wf, user_id=request.user.id, draft=request.data["draft"])
            if request.data.get("name"):
                wf.name = request.data["name"].strip()
            if "description" in request.data:
                wf.description = request.data.get("description") or ""
            wf.save(update_fields=["name", "description", "updated_at"])
            return Response(_workflow_json(wf))
        except TeamDomainError as exc:
            return _error_response(exc)

    def delete(self, request, slug, project_id, workflow_id):
        """删除流程定义：仍有活跃绑定引用其任一版本时拒绝（fail-closed）。"""
        wf = self._get(slug, project_id, workflow_id)
        if not wf:
            return Response({"error": "not found"}, status=404)
        from plane.orchestration.models import ProjectTeamBinding
        referenced = ProjectTeamBinding.objects.filter(
            workflow_version__workflow=wf, status=ProjectTeamBinding.Status.ACTIVE).exists()
        if referenced:
            return Response(error_payload("workflow_in_use"), status=409)
        wf.delete()
        return Response(status=204)


class WorkflowVersionsEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_MEMBER)  # 授权声明（default-deny 基类）
    def post(self, request, slug, project_id, workflow_id):
        """存草稿版本（发布前置）。"""
        wf = WorkflowDefinition.objects.filter(
            project__workspace__slug=slug, project_id=project_id, id=workflow_id).first()
        if not wf:
            return Response({"error": "not found"}, status=404)
        try:
            version = workflows.save_draft_version(workflow=wf, user_id=request.user.id)
            return Response(_version_json(version), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)


class WorkflowPublishEndpoint(OrchestrationBaseView):
    project_roles = (PJ_MEMBER, PJ_ADMIN)  # 授权声明（default-deny 基类）
    def post(self, request, slug, project_id, workflow_id, version_id):
        wf = WorkflowDefinition.objects.filter(
            project__workspace__slug=slug, project_id=project_id, id=workflow_id).first()
        if not wf:
            return Response({"error": "not found"}, status=404)
        try:
            version = workflows.start_publish(workflow=wf, user_id=request.user.id, version_id=version_id)
            # 引擎已配置（ORCHESTRATION_AIRFLOW_*）→ 真实发布链：渲染落盘→轮询就绪→激活
            # 未配置（本地无引擎）→ 过渡直接 finish（engine_deploy_ref 占位）
            import os
            from pathlib import Path as _Path
            # 引擎判定须兼容换票制（12-01 实证：只认静态 TOKEN 致走假发布分支，
            # 版本标 published 但 DAG 从未落盘——占位 pending_worker 掩盖了未发布）
            _engine_ready = os.environ.get("ORCHESTRATION_AIRFLOW_BASE_URL") and (
                os.environ.get("ORCHESTRATION_AIRFLOW_TOKEN")
                or (os.environ.get("ORCHESTRATION_AIRFLOW_USERNAME")
                    and os.environ.get("ORCHESTRATION_AIRFLOW_PASSWORD")))
            if _engine_ready:
                from .worker import publish_workflow
                result = publish_workflow(
                    workflow_id=wf.id, version_number=version.version,
                    definition=version.definition, definition_hash=version.content_hash,
                    dag_root=_Path(os.environ.get("ORCHESTRATION_DAG_ROOT", "/tmp/orchestration-dags")))
                if result["status"] == "published":
                    workflows.finish_publish(version=version, engine_deploy_ref=result["engine_deploy_ref"])
                # 窗口内未就绪（dag processor 扫描周期长）：不判失败——保持
                # publishing 由 worker 对账收尾（600s 预算，超龄 15 分钟才 failed）
            else:
                workflows.finish_publish(version=version, engine_deploy_ref={"pending_worker": True})
            version.refresh_from_db()
            return Response(_version_json(version))
        except TeamDomainError as exc:
            return _error_response(exc)


class ProjectBindingsEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_MEMBER)  # 授权声明（default-deny 基类）
    def get(self, request, slug, project_id):
        bindings = ProjectTeamBinding.objects.filter(
            project__workspace__slug=slug, project_id=project_id)
        return Response([_binding_json(b) for b in bindings])

    def post(self, request, slug, project_id):
        project = Project.objects.filter(workspace__slug=slug, id=project_id).first()
        if not project:
            return Response({"error": "not found"}, status=404)
        team = AgentTeam.objects.filter(workspace__slug=slug, id=request.data.get("teamId")).first()
        if not team:
            return Response(error_payload("agent_team_not_found"), status=404)
        # 两步绑定（成员收敛 §3.1）：workflowVersionId 可省（先绑团队后挂版本）
        version = None
        if request.data.get("workflowVersionId"):
            version = WorkflowVersion.objects.filter(id=request.data.get("workflowVersionId")).first()
            if not version:
                return Response(error_payload("workflow_version_not_found"), status=404)
        try:
            binding = services.bind_project(
                project=project, team=team, user_id=request.user.id,
                is_admin=_is_workspace_admin(request.user, slug), workflow_version=version,
            )
            return Response(_binding_json(binding), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)

    def patch(self, request, slug, project_id):
        """升级绑定到新流程版本。"""
        binding = ProjectTeamBinding.objects.filter(
            project__workspace__slug=slug, project_id=project_id,
            status=ProjectTeamBinding.Status.ACTIVE).first()
        if not binding:
            return Response(error_payload("project_team_binding_not_found"), status=404)
        version = WorkflowVersion.objects.filter(id=request.data.get("workflowVersionId")).first()
        if not version:
            return Response(error_payload("workflow_version_not_found"), status=404)
        try:
            services.upgrade_binding(binding=binding, user_id=request.user.id,
                                     is_admin=_is_workspace_admin(request.user, slug), workflow_version=version)
            return Response(_binding_json(binding))
        except TeamDomainError as exc:
            return _error_response(exc)


# ---------------------------------------------------------------- 执行与审批


class ProjectTeamPanelEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_GUEST)  # 授权声明（default-deny 基类）
    """项目卡团队徽章（§12.2）：绑定的团队名 + 在岗/等待计数；未绑定返回 null。"""

    def get(self, request, slug, project_id):
        binding = ProjectTeamBinding.objects.filter(
            project__workspace__slug=slug, project_id=project_id,
            status=ProjectTeamBinding.Status.ACTIVE).select_related("team").first()
        if not binding:
            # 未绑定是正常态：204 空体（前端按 null 处理），不造 {"panel": null} 包装
            return Response(status=204)
        from .state_machine import TERMINAL_STATUSES
        active = WorkItemExecution.objects.filter(
            binding=binding).exclude(business_status__in=list(TERMINAL_STATUSES))
        return Response({
            "projectId": str(project_id),
            "teamId": binding.team_id,
            "teamName": binding.team.name,
            "activeAgentCount": active.filter(business_status="running").count(),
            "waitingDecisionCount": BusinessApproval.objects.filter(
                execution__binding=binding, result=BusinessApproval.Result.PENDING).count(),
        })


class ProjectExecutionsEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_GUEST)  # 授权声明（default-deny 基类）
    def get(self, request, slug, project_id):
        executions = WorkItemExecution.objects.filter(
            binding__project__workspace__slug=slug, binding__project_id=project_id,
        ).order_by("-updated_at")
        return Response([_execution_json(e) for e in executions])


class ToolCatalogEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)

    def get(self, request, slug):
        from .tool_registry import list_tool_catalog
        return Response(list_tool_catalog())


class ApprovalsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    @staticmethod
    def _user_in_execution_team(user_id, approval) -> bool:
        """未指定审批人时：可答范围 = 执行冻结名册的 human 成员（§3.3）。

        冻结名册缺 userId（存量执行快照）→ 回退按绑定团队当前 enabled human 成员判。
        """
        members = ((approval.execution.frozen_context or {}).get("members") or [])
        frozen = [m for m in members if m.get("kind") == "human" and m.get("userId")]
        if frozen:
            return str(user_id) in {str(m.get("userId")) for m in frozen}
        return approval.execution.binding.team.members.filter(
            kind=AgentTeamMember.Kind.HUMAN, enabled=True, user_id=user_id).exists()

    def get(self, request, slug):
        """当前用户的待办/已办审批（跨项目）——列表自带详情面所需全部字段。

        可见性：指定审批人（assignee=request.user）或未指定时团队 human 成员（§3.3 收窄）。
        """
        approvals = BusinessApproval.objects.filter(
            execution__binding__project__workspace__slug=slug,
        ).filter(_approval_visible_q(request.user)).select_related(
            "execution", "execution__issue", "execution__issue__project",
            "execution__binding", "execution__binding__team", "answered_by",
        ).prefetch_related("candidates__user").order_by("-created_at").distinct()
        visible = [a for a in approvals
                   if a.candidates.exists() or self._user_in_execution_team(request.user.id, a)]
        return Response([_approval_json(a) for a in visible])

    def patch(self, request, slug, approval_id):
        """团队负责人/工作区管理员调整 PENDING 确认单候选人，保留审计历史。"""
        approval = BusinessApproval.objects.filter(
            execution__binding__project__workspace__slug=slug, id=approval_id,
        ).select_related("execution", "execution__binding__team").first()
        if not approval:
            return Response({"error": "not found"}, status=404)
        team = approval.execution.binding.team
        if not (_is_workspace_admin(request.user, slug) or team.created_by_id == request.user.id):
            return Response({"error": "not found"}, status=404)
        if approval.result != BusinessApproval.Result.PENDING:
            return Response(error_payload("approval_already_settled", "already answered"), status=409)
        raw = request.data.get("candidateUserIds")
        if not isinstance(raw, list):
            return Response(error_payload("workflow_node_invalid", "candidateUserIds must be an array"), status=400)
        candidate_ids = list(dict.fromkeys(str(v) for v in raw))
        eligible = set(team.members.filter(
            kind=AgentTeamMember.Kind.HUMAN, enabled=True,
            user_id__in=candidate_ids).values_list("user_id", flat=True))
        if len(eligible) != len(candidate_ids):
            return Response(error_payload("workflow_approver_not_in_team", "Candidate outside team roster"), status=400)
        if not candidate_ids and not team.members.filter(kind=AgentTeamMember.Kind.HUMAN, enabled=True).exists():
            return Response(error_payload("workflow_approver_unavailable", "No eligible responder"), status=400)
        from django.db import transaction
        from .models import BusinessApprovalCandidate
        with transaction.atomic():
            previous = [str(v) for v in approval.candidates.values_list("user_id", flat=True)]
            approval.candidates.all().delete()
            BusinessApprovalCandidate.objects.bulk_create([
                BusinessApprovalCandidate(approval=approval, user_id=user_id)
                for user_id in candidate_ids
            ])
            approval.candidate_history = list(approval.candidate_history or []) + [{
                "at": timezone.now().isoformat(), "by": str(request.user.id),
                "previous": previous, "current": candidate_ids,
            }]
            approval.save(update_fields=["candidate_history", "updated_at"])
        from .execution_status import refresh_execution_status
        refresh_execution_status(approval.execution, event_id=f"approval-candidates:{approval.id}:{len(approval.candidate_history)}")
        return Response(_approval_json(approval))

    def post(self, request, slug, approval_id):
        """审批作答（approved/rejected + 理由）；恢复执行经 outbox 由 worker 投递。"""
        approval = BusinessApproval.objects.filter(
            execution__binding__project__workspace__slug=slug, id=approval_id,
        ).filter(_approval_visible_q(request.user)).select_related(
            "execution", "execution__binding", "execution__binding__team", "answered_by",
        ).prefetch_related("candidates__user").first()
        if not approval:
            return Response({"error": "not found"}, status=404)
        if not approval.candidates.exists() and not self._user_in_execution_team(request.user.id, approval):
            return Response({"error": "not found"}, status=404)
        if approval.result != BusinessApproval.Result.PENDING:
            return Response(error_payload("approval_already_settled", "already answered"), status=409)
        decision = request.data.get("decision")
        _definition = _frozen_definition(approval.execution)
        _node_def = next((n for n in (_definition.get("nodes") or [])
                          if n.get("key") == approval.node_ref), {})
        # 收件箱确认人由团队/候选人授权，不保证是项目成员；取消当前执行复用同一作答身份。
        if request.data.get("cancelExecution") is True:
            if _node_def.get("type") != "human_approval":
                return Response(error_payload("workflow_node_invalid", "Only human approvals can cancel execution"), status=400)
            from . import execution as execution_svc
            try:
                cancelled = execution_svc.cancel_execution(
                    execution=approval.execution, event_id=f"approval-cancel:{approval.id}")
            except TeamDomainError as exc:
                return _error_response(exc)
            approval.refresh_from_db()
            return Response({
                "id": str(approval.id), "result": approval.result,
                "businessStatus": cancelled.business_status,
            })
        if decision not in ("approved", "rejected"):
            return Response({"error": "decision must be approved/rejected"}, status=400)
        if decision == "rejected" and request.data.get("previewRedo"):
            definition = _frozen_definition(approval.execution)
            action = str(request.data.get("redoAction") or "redo_content")
            if action not in REDO_ACTIONS:
                return Response(error_payload("workflow_node_invalid", "Unknown redo action"), status=400)
            target, options, reason = _resolve_redo_target(
                approval, definition=definition, action=action, requested=request.data.get("targetNodeRef"))
            if reason == "no_upstream" and action == "redispatch":
                # 上游没有负责决定下一步的步骤：这是定不下目标，不是没有可退回的上游，绝不能终止执行。
                return Response(_redo_choice_error(approval, definition, action, options, "not_dispatchable"), status=409)
            if reason == "no_upstream":
                return Response({"noTarget": True, "terminal": "cancelled"})
            if reason is not None:
                return Response(_redo_choice_error(approval, definition, action, options, reason), status=409)
            from .graph_utils import descendants
            from .redo_targets import started_step_keys
            affected = {target["key"]} | descendants(definition, target["key"])
            # 只列已经开始过的步骤：还没轮到的步骤谈不上「重新执行」。
            redone = affected & started_step_keys(approval.execution)
            nodes = definition.get("nodes", [])
            order = {n.get("key"): n.get("order", 0) for n in nodes}
            successful = set(approval.execution.node_records.filter(status="success").values_list("node_key", flat=True))
            return Response({
                "target": {"key": target["key"], "name": target.get("name") or target["key"]},
                "targets": _redo_targets_json(approval.execution, definition, options),
                "affectedSteps": [{"key": n.get("key"), "name": n.get("name") or n.get("key"),
                                   "nodeType": n.get("type")}
                                  for n in sorted(nodes, key=lambda n: order.get(n.get("key"), 0))
                                  if n.get("key") in redone],
                "preservedSteps": [{"key": n.get("key"), "name": n.get("name") or n.get("key"),
                                    "nodeType": n.get("type")}
                                   for n in nodes if n.get("key") in successful and n.get("key") not in affected],
            })
        # 人工确认节点作答前的校验先于一切状态变更（只读的驳回预览不在此列）。
        _answer_error = _human_step_answer_error(
            request, approval, definition=_definition, node=_node_def, decision=decision)
        if _answer_error is not None:
            return _answer_error
        # 点了选项按钮答复数字员工的求助：选项必须是这张确认单上真实存在的，先于一切状态变更校验。
        _option_label = str(request.data.get("optionLabel") or "").strip()
        if _option_label and not any(
                str(option.get("label") or "").strip() == _option_label for option in (approval.options or [])):
            return Response(error_payload("workflow_node_invalid", "Unknown option"), status=400)
        if decision == "approved":
            from django.db import transaction
            with transaction.atomic():
                approval = BusinessApproval.objects.select_for_update().get(id=approval.id)
                if approval.result != BusinessApproval.Result.PENDING:
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                approval.result = decision
                approval.reason = request.data.get("reason", "")
                approval.answered_at = timezone.now()
                approval.answered_by = request.user
                approval.save(update_fields=["result", "reason", "answered_at", "answered_by"])
        else:
            approval.reason = request.data.get("reason", "")
        def _mark_rejected():
            from django.db import transaction
            with transaction.atomic():
                locked = BusinessApproval.objects.select_for_update().get(id=approval.id)
                if locked.result != BusinessApproval.Result.PENDING:
                    return False
                locked.result = BusinessApproval.Result.REJECTED
                locked.reason = request.data.get("reason", "")
                locked.answered_at = timezone.now()
                locked.answered_by = request.user
                locked.save(update_fields=["result", "reason", "answered_at", "answered_by"])
            approval.result = BusinessApproval.Result.REJECTED
            approval.reason = locked.reason
            approval.answered_at = locked.answered_at
            approval.answered_by = request.user
            return True
        from . import execution as execution_svc
        # agent 求助单（AI 节点发起，能力化人工介入）：答复 = 补充资料 →
        # 同节点重跑（attempt+1，prompt 注入答复）；拒绝 = 终止执行。
        # 通过且无原因时给「确认继续」兜底，避免空重跑让 agent 重复问 NEED_INPUT。
        _node_type = _node_def.get("type")
        if approval.kind == BusinessApproval.Kind.BRANCH_SELECTION:
            if decision == BusinessApproval.Result.REJECTED and request.data.get("retryRouting"):
                if _node_def.get("byHuman"):
                    return Response(error_payload("workflow_node_invalid", "Choose branches to continue"), status=400)
                from .routing_fallback import retry_branch_selection
                retry_branch_selection(approval=approval)
                return Response({"id": str(approval.id), "result": "superseded", "retrying": True})
            if decision != BusinessApproval.Result.APPROVED:
                approval.result = BusinessApproval.Result.PENDING
                approval.answered_at = None
                approval.answered_by = None
                approval.save(update_fields=["result", "answered_at", "answered_by"])
                return Response(error_payload("workflow_node_invalid", "Choose branches to continue"), status=400)
            _original_branch_supplements = approval.branch_supplements or []
            _mounted_branch_asset_ids = [
                str(asset_id) for item in _original_branch_supplements
                for asset_id in (item.get("attachmentIds") or [])]
            try:
                from .answer_content import assemble_answer_content
                from .routing_fallback import answer_branch_selection
                _content = assemble_answer_content(
                    approval=approval, data=request.data, definition=_definition)
                answer_branch_selection(
                    approval=approval, selected=request.data.get("selectedBranches") or [],
                    content=_content)
                _reclaim_unlinked(
                    approval, _content["mergedAssetIds"],
                    additional_asset_ids=_content["mountedBranchAssetIds"])
            except TeamDomainError as exc:
                approval.result = BusinessApproval.Result.PENDING
                approval.answered_at = None
                approval.answered_by = None
                approval.branch_supplements = _original_branch_supplements
                approval.save(update_fields=["result", "answered_at", "answered_by", "branch_supplements"])
                return _error_response(exc)
            return Response({
                **_approval_json(approval),
                "attachmentResults": _content["attachmentResults"],
            })
        if _node_type in ("ai", "condition"):
            if decision == BusinessApproval.Result.REJECTED:
                if not _mark_rejected():
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                try:
                    execution_svc.cancel_execution(
                        execution=approval.execution, event_id=f"approval:{approval.id}")
                except Exception:
                    pass
                return Response({"id": str(approval.id), "result": decision})
            try:
                execution_svc.on_ask_answered(
                    execution_id=approval.execution_id, event_id=f"approval:{approval.id}")
            except execution_svc.TeamDomainError as exc:
                # 这次执行接不下这个答复（已结束等）：问题保持待答复，而不是记成已答复却没人推进。
                BusinessApproval.objects.filter(id=approval.id, result=BusinessApproval.Result.APPROVED).update(
                    result=BusinessApproval.Result.PENDING, reason="", answered_at=None, answered_by=None)
                return _error_response(exc)
            from .node_runtime import AttemptReason, NodeRuntimeRecord, snapshot_attempt
            record = NodeRuntimeRecord.objects.filter(
                execution=approval.execution, node_key=approval.node_ref).first()
            # 点了选项按钮：所选的选项就是答复内容——交给数字员工，也记在这张确认单上
            #（此前选项值丢了，员工只拿到一句「已确认，按你的判断继续」，全靠自己猜）。
            if _option_label:
                BusinessApproval.objects.filter(id=approval.id).update(selected_branches=[_option_label])
            human_answer = (
                (f"{(approval.reason or '').strip()}\n\n（选择：{_option_label}）" if (approval.reason or "").strip()
                 else _option_label) if _option_label
                else ((approval.reason or "").strip() or "已确认，按你的判断继续。"))
            attempt = (record.attempt + 1) if record else 1
            # 答复附件（2026-11-14）：agent 问「要文档」而文本框答不了——答复面板
            # 可传附件，服务端用评论附件同源管线解析成文本并入重跑 prompt。
            # approval.reason 保持纯手输文本（展示面不掺解析内容）。
            # C7：请求附件 ∪ 审批挂载附件（刷新后面板从挂载恢复）去重合并——
            # 挂载过又没随本次提交的也不会漏带。
            _merged_asset_ids = list(dict.fromkeys(
                [str(a) for a in (request.data.get("attachment_ids") or [])]
                + [str(a) for a in (approval.attachment_ids or [])]))
            _attachment_blocks, _attachment_results = answer_attachment_results(
                _merged_asset_ids,
                workspace_id=approval.execution.binding.project.workspace_id)
            if _attachment_blocks:
                human_answer = human_answer + "\n\n" + "\n".join(_attachment_blocks)
            if record:
                # 新一轮必须在发出求助的那一轮彻底结束之后才开始。
                _wait_for_ask_seal(record)
                # 答复 → 节点从 waiting_human 回到 running（重跑），观察循环继续等其
                # 终态。B1（2026-11-14）：人工答复=新一轮——failure_retries 清零
                #（失败重派预算不与问询-答答复共线），答复落 human_answer 供后续
                # 失败自动重派随行携带。
                # 快照当前轮（含 trace/产出），reset 后开始新轮（12-07 消息流按轮回放）
                attempt = snapshot_attempt(record, reason=AttemptReason.ASK_ANSWER,
                                           trigger=human_answer)
                record.failure_retries = 0
                record.human_answer = human_answer
                record.save(update_fields=["attempts", "attempt", "status", "trace", "result",
                                           "failure_retries", "human_answer", "round_started_at",
                                           "updated_at"])
            payload = {
                "executionId": approval.execution_id, "nodeKey": approval.node_ref,
                "attempt": attempt,
                "humanAnswer": human_answer,
            }
            from .tasks import defer_command, node_lock
            defer_command(
                idempotency_key=f"agent_call:{approval.execution_id}:{approval.node_ref}:{attempt}",
                task_name="orchestration.agent_invoke",
                payload=payload, lock=node_lock(approval.execution_id, approval.node_ref))
            # 答答回写卡评论（C2，2026-11-15）：补料内容以答者身份落到动态流
            # ——团队可见、事后可追溯；附件挂到该评论（UI 按评论附件渲染，
            # 后续 prompt 组装经评论附件管线同样可见）。失败不阻断作答
            #（回写非事实源，重跑注入以 humanAnswer 为权威通道）。
            # 12-08 单一真值：答复文本在 approval.reason、附件在 attachment_ids，
            # 不再投影成评论（消息流读审批事件，agent 取答复走 ask-mcp/human_answer）；
            # 附件纳入作答即认领（未纳入的由下方回收）。
            _reclaim_approval_assets(
                approval, keep_asset_ids={str(i) for i in _merged_asset_ids})
            # C4：附件解析结果随作答响应回告（前端汇总提示「哪些能读/哪些要人工看/
            # 哪些没带上」），作答人不再对解析失败无感知。
            return Response({"id": str(approval.id), "result": decision,
                             "attachmentResults": _attachment_results})
        if decision == BusinessApproval.Result.REJECTED:
            if _node_def.get("options"):
                # 画布自定义选项：维持「终止」语义（v2 定案——自定义流程不被动改）
                if not _mark_rejected():
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                # 选了哪个终止选项先落到节点记录，再终止：记录里看得到是哪一项。
                _chosen = _chosen_option(
                    approval, node=_node_def, value=request.data.get("optionValue"))
                if _chosen is not None:
                    from .node_runtime import NodeRuntimeRecord
                    from .execution import CHOSEN_OPTION_PREFIX
                    NodeRuntimeRecord.objects.filter(
                        execution=approval.execution, node_key=approval.node_ref,
                    ).update(result={
                        "output": f"{CHOSEN_OPTION_PREFIX}{_chosen.get('label')}",
                        "choice": decision,
                        "chosenOption": {"value": _chosen.get("value"), "label": _chosen.get("label")},
                    })
                try:
                    execution_svc.cancel_execution(
                        execution=approval.execution, event_id=f"approval:{approval.id}")
                except Exception:
                    pass  # 执行已终态/冲突时审批记录仍成立
                _discard_branch_supplements(approval)
                return Response({"id": str(approval.id), "result": decision})
            # 默认形态驳回 = 重做（v2 定案 2026-11-15）：意见+附件作为修改
            # 要求注入上游最近 AI 节点重跑，跑完自动重新进入确认
            _merged = list(dict.fromkeys(
                [str(a) for a in (request.data.get("attachment_ids") or [])]
                + [str(a) for a in (approval.attachment_ids or [])]))
            _blocks, _results = answer_attachment_results(
                _merged, workspace_id=approval.execution.binding.project.workspace_id)
            _feedback = (approval.reason or "").strip() or "请重新核对并修正。"
            if _blocks:
                _feedback = _feedback + "\n\n" + "\n".join(_blocks)
            # 驳回 = 把工作退回给上游某一步的负责人（2026-12-27 修订）：可以退回上游
            # 任意一步，默认退给最近的一步；默认重做，负责决定下一步的步骤可以重派。
            # - 上游是人工步骤 → 退回该步骤重新确认（on_human_return）
            # - 上游是数字员工/工具步骤 → 重做该步骤（on_human_redo）
            # - 没有可退回的上游（单节点流程）→ 无对象可退，按终止收口
            # 此前无对象可退时 redo 抛错被 except: pass 吞掉，执行永久卡在
            # waiting_human（12-06 回归实测）。
            _redo_action = str(request.data.get("redoAction") or "redo_content")
            if _redo_action not in REDO_ACTIONS:
                return Response(error_payload("workflow_node_invalid", "Unknown redo action"), status=400)
            _return_target, _options, _reason = _resolve_redo_target(
                approval, definition=_definition, action=_redo_action,
                requested=request.data.get("targetNodeRef"))
            if _reason == "no_upstream" and _redo_action == "redispatch":
                # 同上：重派却没有负责决定下一步的上游步骤，按目标不合法处理，不终止执行。
                return Response(
                    _redo_choice_error(approval, _definition, _redo_action, _options, "not_dispatchable"), status=409)
            if _reason in ("target_required", "not_dispatchable"):
                approval.result = BusinessApproval.Result.PENDING
                approval.reason = ""
                approval.answered_at = None
                approval.answered_by = None
                approval.save(update_fields=["result", "reason", "answered_at", "answered_by"])
                return Response(
                    _redo_choice_error(approval, _definition, _redo_action, _options, _reason), status=409)
            if _return_target is None:
                if not _mark_rejected():
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                try:
                    execution_svc.cancel_execution(
                        execution=approval.execution, event_id=f"approval:{approval.id}")
                except Exception:
                    logger.exception("驳回无上游可退时取消失败（审批记录仍成立）")
                _discard_branch_supplements(approval)
                _reclaim_unlinked(approval, _merged)
                return Response({"id": str(approval.id), "result": decision,
                                 "attachmentResults": _results,
                                 "terminal": "cancelled"})
            try:
                if _return_target.get("type") == "human_approval" and _redo_action != "redispatch":
                    _, _target_def = execution_svc.on_human_return(
                        execution_id=approval.execution_id, node_ref=approval.node_ref,
                        feedback=_feedback, event_id=f"approval:{approval.id}",
                        target_node_ref=_return_target.get("key"), requested_by=request.user,
                        approval_id=approval.id, answer_reason=(approval.reason or "").strip())
                else:
                    _, _target_def = execution_svc.on_human_redo(
                        execution_id=approval.execution_id, node_ref=approval.node_ref,
                        feedback=_feedback, event_id=f"approval:{approval.id}",
                        target_node_ref=_return_target.get("key"), requested_by=request.user,
                        approval_id=approval.id, redo_action=_redo_action,
                        answer_reason=(approval.reason or "").strip())
            except TeamDomainError as exc:
                if exc.code == "approval_already_settled":
                    return _error_response(exc)
                approval.refresh_from_db()
                if approval.result != BusinessApproval.Result.PENDING:
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                approval.result = BusinessApproval.Result.PENDING
                approval.reason = ""
                approval.answered_at = None
                approval.answered_by = None
                approval.save(update_fields=["result", "reason", "answered_at", "answered_by"])
                return _error_response(exc)
            except Exception:
                approval.refresh_from_db()
                if approval.result != BusinessApproval.Result.PENDING:
                    return Response(error_payload("approval_already_settled", "already answered"), status=409)
                approval.result = BusinessApproval.Result.PENDING
                approval.reason = ""
                approval.answered_at = None
                approval.answered_by = None
                approval.save(update_fields=["result", "reason", "answered_at", "answered_by"])
                logger.exception("人工驳回重做派发失败 execution=%s node=%s",
                                 approval.execution_id, approval.node_ref)
                return Response(error_payload("engine_clear_failed", "Rerun preparation failed"), status=500)
            _discard_branch_supplements(approval)
            _reclaim_unlinked(approval, _merged)
            _rerun = approval.execution.reruns.order_by("-created_at").first()
            return Response({"id": str(approval.id), "result": decision,
                             "attachmentResults": _results,
                             "rerunId": str(_rerun.id) if _rerun else None,
                             "rerunCount": len(_rerun.affected_node_keys or []) if _rerun else 0})
        else:
            # 人工节点通过（v2）：拍板备注 + 附件内容落节点 output——下游节点
            # prompt 经 prior_outputs 携带（确认人说的「按 480 确认」下一段可见）
            from .answer_content import assemble_answer_content, persist_answer_content
            from .node_runtime import NodeRuntimeRecord
            from .output_artifacts import persist_large_text_output
            from .execution import CHOSEN_OPTION_PREFIX
            from .graph_utils import manual_dispatch_source
            # 旧快照的自定义表态仍按原规则写入公共产出第一行。
            _chosen = _chosen_option(approval, node=_node_def, value=request.data.get("optionValue"))
            _choice_line = f"{CHOSEN_OPTION_PREFIX}{_chosen.get('label')}" if _chosen is not None else ""
            _next_step_target = manual_dispatch_source(_definition, approval.node_ref)
            _original_branch_supplements = approval.branch_supplements or []
            try:
                _content = assemble_answer_content(
                    approval=approval, data=request.data, definition=_definition)
                _results = _content["attachmentResults"]
                _answer_text = "\n".join(part for part in (
                    _choice_line, _content["output"],
                ) if part)
                _answer_record = NodeRuntimeRecord.objects.filter(
                    execution=approval.execution, node_key=approval.node_ref).first()
                _answer_artifacts = persist_large_text_output(
                    execution=approval.execution, node_key=approval.node_ref,
                    text=_answer_text, attempt=_answer_record.attempt if _answer_record else 1,
                    producer_id=str(request.user.id))
                def _apply_selection():
                    from .routing_fallback import apply_human_next_step
                    apply_human_next_step(
                        execution=approval.execution, node_ref=approval.node_ref,
                        selected=request.data.get("selectedBranches") or [])

                persist_answer_content(
                    approval=approval, content=_content,
                    result_extra={
                        "output": _answer_text,
                        "choice": decision, "artifacts": _answer_artifacts,
                        **({"chosenOption": {"value": _chosen.get("value"), "label": _chosen.get("label")}}
                           if _chosen is not None else {}),
                    },
                    apply_selection=_apply_selection if _next_step_target is not None else None)
            except TeamDomainError as exc:
                # 节点记录写入已随事务回滚；确认单回到待答，这次作答不算数。
                logger.error("人工确认所选下一步写入失败 approval=%s code=%s", approval.id, exc.code)
                approval.result = BusinessApproval.Result.PENDING
                approval.reason = ""
                approval.answered_at = None
                approval.answered_by = None
                approval.branch_supplements = _original_branch_supplements
                approval.save(update_fields=["result", "reason", "answered_at", "answered_by", "branch_supplements"])
                return _error_response(exc)
            _reclaim_unlinked(
                approval, _content["mergedAssetIds"],
                additional_asset_ids=_content["mountedBranchAssetIds"])
            if getattr(approval, "in_turn", False):
                # in-turn 求助（11-25 终态 §二）：员工 turn 仍阻塞在
                # request_human_input 工具上等待——答复只需落审批记录（
                # ask-mcp 轮询取走），**不触发**恢复/重跑：重跑会杀掉还活着
                # 的 turn、丢失全部执行上下文（闭环验证实证：attempt 4 重跑
                # 撞网关 turn_failed）。等待中的节点状态由 turn 自然收口。
                # 12-08 单一真值：不再投影成评论（消息流读审批事件）。
                return Response({"id": approval.id, "result": approval.result, "attachmentResults": _results})
            # 人工恢复命令（worker 兜底推进；本地无 worker 时由过渡内联处理）
            from .tasks import defer_command, node_lock
            defer_command(
                idempotency_key=f"approval:{approval.id}",
                task_name="orchestration.human_resume",
                payload={"executionId": approval.execution_id, "approvalId": approval.id},
                lock=node_lock(approval.execution_id, approval.node_ref))
            # 双保险之一：作答即内联推进执行状态（即时生效，无 worker 环境也可用）；
            # 另一道是 worker 对该命令的幂等消费（已推进过按 409 视为已办）。
            # 勿删此段——删后无 worker 环境人工确认推不动，且要吃轮询延迟。

            try:
                execution_svc.on_human_resume(
                    execution_id=approval.execution_id, node_ref=approval.node_ref,
                    event_id=f"approval:{approval.id}")
            except Exception:
                pass  # 执行未在等待态（终态/冲突）时审批仍成立
            # 12-08 单一真值：不再投影成评论（消息流读审批事件）。
        return Response({"id": approval.id, "result": approval.result, "attachmentResults": _results})


class ApprovalAttachmentsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_MEMBER, WS_MEMBER)  # 授权声明（default-deny 基类）
    """审批答复附件挂载（C7）：作答前随传随挂——刷新/换人不丢，作答时与请求合并。

    POST {asset_id} 幂等挂载；DELETE ?asset_id= 卸载。可见性/可答范围与作答端点一致
    （指定审批人或团队 human 成员）；仅 PENDING 期可改。
    """

    def _load(self, request, slug, approval_id, *, for_update=False):
        approval = BusinessApproval.objects.filter(
            execution__binding__project__workspace__slug=slug, id=approval_id,
        ).filter(_approval_visible_q(request.user))
        if for_update:
            approval = approval.select_for_update(of=("self",))
        approval = approval.select_related(
            "execution", "execution__binding__team").prefetch_related("candidates").first()
        if approval and not approval.candidates.exists() and not ApprovalsEndpoint._user_in_execution_team(
                request.user.id, approval):
            return None
        return approval

    def _branch_is_valid(self, approval, branch: str) -> bool:
        from .graph_utils import condition_branch_labels
        definition = _frozen_definition(approval.execution)
        target = choice_target(definition, approval.node_ref)
        return bool(target and branch in condition_branch_labels(definition, target["key"]))

    @transaction.atomic
    def patch(self, request, slug, approval_id):
        """保存方向说明草稿（附件仍走同端点 POST/DELETE），仅待答时允许。"""
        approval = self._load(request, slug, approval_id, for_update=True)
        if not approval:
            return Response({"error": "not found"}, status=404)
        if approval.result != BusinessApproval.Result.PENDING:
            return Response(error_payload("approval_already_settled"), status=409)
        branch = str(request.data.get("branch") or "")
        if not self._branch_is_valid(approval, branch):
            return Response(error_payload("next_step_required"), status=400)
        drafts = list(approval.branch_supplements or [])
        draft = next((item for item in drafts if item.get("branch") == branch), None)
        if draft is None:
            draft = {"branch": branch, "reason": "", "attachmentIds": []}
            drafts.append(draft)
        draft["reason"] = str(request.data.get("reason") or "")
        approval.branch_supplements = drafts
        approval.save(update_fields=["branch_supplements", "updated_at"])
        return Response({"branchSupplements": drafts})

    @transaction.atomic
    def post(self, request, slug, approval_id):
        from plane.db.models import FileAsset
        approval = self._load(request, slug, approval_id, for_update=True)
        if not approval:
            return Response({"error": "not found"}, status=404)
        if approval.result != BusinessApproval.Result.PENDING:
            return Response({"error": "already answered"}, status=409)
        asset_id = str(request.data.get("asset_id") or "")
        if not FileAsset.objects.filter(
                id=asset_id, workspace_id=approval.execution.binding.project.workspace_id,
                is_uploaded=True).exists():
            return Response({"error": "asset not found in workspace"}, status=400)
        branch = str(request.data.get("branch") or "")
        if branch:
            # 方向附件只挂到方向草稿，不进入公共 attachment_ids。
            if not self._branch_is_valid(approval, branch):
                return Response(error_payload("next_step_required"), status=400)
            drafts = list(approval.branch_supplements or [])
            draft = next((item for item in drafts if item.get("branch") == branch), None)
            if draft is None:
                draft = {"branch": branch, "reason": "", "attachmentIds": []}
                drafts.append(draft)
            ids = list(draft.get("attachmentIds") or [])
            if asset_id not in ids:
                ids.append(asset_id)
            draft["attachmentIds"] = ids
            approval.branch_supplements = drafts
            approval.save(update_fields=["branch_supplements", "updated_at"])
            return Response({"branchSupplements": drafts})
        ids = list(approval.attachment_ids or [])
        if asset_id not in ids:
            ids.append(asset_id)
            approval.attachment_ids = ids
            approval.save(update_fields=["attachment_ids", "updated_at"])
        return Response({"attachments": ids})

    @transaction.atomic
    def delete(self, request, slug, approval_id):
        approval = self._load(request, slug, approval_id, for_update=True)
        if not approval:
            return Response({"error": "not found"}, status=404)
        if approval.result != BusinessApproval.Result.PENDING:
            return Response({"error": "already answered"}, status=409)
        asset_id = str(request.query_params.get("asset_id") or "")
        branch = str(request.query_params.get("branch") or "")
        drafts = list(approval.branch_supplements or [])
        if branch:
            for draft in drafts:
                if draft.get("branch") == branch:
                    draft["attachmentIds"] = [
                        value for value in (draft.get("attachmentIds") or []) if str(value) != asset_id]
            approval.branch_supplements = drafts
            approval.save(update_fields=["branch_supplements", "updated_at"])
        ids = list(approval.attachment_ids or [])
        if not branch:
            ids = [i for i in ids if str(i) != asset_id]
            approval.attachment_ids = ids
            approval.save(update_fields=["attachment_ids", "updated_at"])
        # 同一 asset 可被公共说明或方向草稿共享；只有完全无引用才允许删除底层文件。
        in_use = any(str(value) == asset_id for value in ids) or any(
            str(value) == asset_id
            for draft in drafts for value in (draft.get("attachmentIds") or []))
        return Response({
            "attachments": ids, "branchSupplements": drafts, "deleteAllowed": not in_use,
        })


class ConnectionsEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_ADMIN, WS_ADMIN)  # 授权声明（default-deny 基类）
    """连接列表/创建（设计 §4；权限：管理员建改删、成员可读）。"""

    def get(self, request, slug):
        from .models import ExternalConnection
        from . import connections as conn_svc
        qs = ExternalConnection.objects.filter(workspace__slug=slug, deleted_at__isnull=True)
        type_filter = request.GET.get("type")
        if type_filter:
            qs = qs.filter(type=type_filter)
        return Response([conn_svc.connection_json(c) for c in qs.order_by("name")])

    def post(self, request, slug):
        from . import connections as conn_svc
        if not _is_workspace_admin(request.user, slug):
            return Response(error_payload("connection_forbidden", "需要工作区管理员权限"), status=403)
        try:
            conn = conn_svc.create_connection(
                workspace_slug=slug, user_id=request.user.id,
                name=request.data.get("name", ""),
                type_=request.data.get("type", ""),
                config=request.data.get("config") or {})
            return Response(conn_svc.connection_json(conn), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)


class ConnectionDetailEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_ADMIN, WS_ADMIN)  # 授权声明（default-deny 基类）
    """编辑/删除（凭据留空=不修改；删除即失效，被引用则 409 带清单）。"""

    def _get(self, slug, conn_id):
        from .models import ExternalConnection
        return ExternalConnection.objects.filter(
            workspace__slug=slug, id=conn_id, deleted_at__isnull=True).first()

    def patch(self, request, slug, conn_id):
        from . import connections as conn_svc
        if not _is_workspace_admin(request.user, slug):
            return Response(error_payload("connection_forbidden", "需要工作区管理员权限"), status=403)
        conn = self._get(slug, conn_id)
        if not conn:
            return Response({"error": "连接不存在"}, status=404)
        try:
            updated = conn_svc.update_connection(
                conn=conn, name=request.data.get("name"),
                config_patch=request.data.get("config") or {})
            return Response(conn_svc.connection_json(updated))
        except TeamDomainError as exc:
            return _error_response(exc)

    def delete(self, request, slug, conn_id):
        from . import connections as conn_svc
        if not _is_workspace_admin(request.user, slug):
            return Response(error_payload("connection_forbidden", "需要工作区管理员权限"), status=403)
        conn = self._get(slug, conn_id)
        if not conn:
            return Response({"error": "连接不存在"}, status=404)
        try:
            conn_svc.delete_connection(conn=conn)
            return Response(status=204)
        except TeamDomainError as exc:
            return _error_response(exc)


class ConnectionTestEndpoint(OrchestrationBaseView):
    workspace_roles = (WS_ADMIN, WS_ADMIN)  # 授权声明（default-deny 基类）
    """独立测试（不改内容）。"""

    def post(self, request, slug, conn_id):
        from . import connections as conn_svc
        from .models import ExternalConnection
        if not _is_workspace_admin(request.user, slug):
            return Response(error_payload("connection_forbidden", "需要工作区管理员权限"), status=403)
        conn = ExternalConnection.objects.filter(
            workspace__slug=slug, id=conn_id, deleted_at__isnull=True).first()
        if not conn:
            return Response({"error": "连接不存在"}, status=404)
        updated = conn_svc._apply_test(conn)
        return Response({"status": updated.status, "statusNote": updated.status_note})


class ConnectionResolveEndpoint(BaseAPIView):
    """内部回调：工具服务/worker 按名称取解密凭据（服务令牌鉴权）。"""

    permission_classes = []
    throttle_classes = []

    def post(self, request):
        import os
        import secrets
        expected = os.environ.get("ORCHESTRATION_INTERNAL_TOKEN", "")
        provided = request.headers.get("X-Orchestration-Token", "")
        if not expected or not secrets.compare_digest(expected, provided):
            return Response({"error": "unauthorized"}, status=401)
        from . import connections as conn_svc
        config = conn_svc.resolve_connection(
            workspace_id=request.data.get("workspaceId"),
            name=request.data.get("name", ""))
        if config is None:
            return Response({"error": "connection not found"}, status=404)
        return Response({"config": config})


class ProjectRuntimeOverviewEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_GUEST)  # 授权声明（default-deny 基类）
    """项目概览运行时区块：绑定 + 计数 + 最近运行动态。"""

    def get(self, request, slug, project_id):
        from .state_machine import TERMINAL_STATUSES
        binding = ProjectTeamBinding.objects.filter(
            project__workspace__slug=slug, project_id=project_id,
            status=ProjectTeamBinding.Status.ACTIVE).select_related("team", "workflow_version", "workflow_version__workflow").first()
        binding_json = None
        if binding:
            version = binding.workflow_version
            binding_json = {
                "id": binding.id, "teamId": binding.team_id, "teamName": binding.team.name,
                "workflowName": version.workflow.name if version else None,
                "workflowId": str(version.workflow_id) if version else None,
                "workflowVersion": version.version if version else None,
                "workflowVersionId": str(version.id) if version else None,
                "updatedAt": binding.updated_at.isoformat(),
            }
        executions = WorkItemExecution.objects.filter(
            binding__project__workspace__slug=slug, binding__project_id=project_id,
        ).select_related("issue").order_by("-updated_at")
        active = [e for e in executions if e.business_status not in TERMINAL_STATUSES]
        runs = [{
            "runId": e.id, "taskId": e.issue_id, "taskTitle": e.issue.name,
            "status": e.business_status,
            "startedAt": e.created_at.isoformat(),
            "finishedAt": e.completed_at.isoformat() if e.completed_at else None,
        } for e in executions[:10]]
        return Response({
            "binding": binding_json,
            "counts": {
                "activeTasks": len(active),
                "waitingHuman": BusinessApproval.objects.filter(
                    execution__binding__project_id=project_id,
                    result=BusinessApproval.Result.PENDING).count(),
                "runningAgents": sum(1 for e in active if e.business_status == "running"),
            },
            # 最近工作项的运行时标记（进行中执行 → issue 打标）
            "tasks": [{
                "issueId": e.issue_id, "externalItemId": str(e.issue_id),
                "controlStatus": e.business_status,
            } for e in active],
            "recentRuns": runs,
        })


class WorkItemStatusActionsEndpoint(OrchestrationBaseView):
    project_roles = (PJ_MEMBER, PJ_MEMBER)

    def get(self, request, slug, project_id, issue_id):
        from plane.db.models import Issue
        from .issue_status_actions import available_issue_actions
        issue = Issue.objects.filter(project__workspace__slug=slug, project_id=project_id, id=issue_id).first()
        if issue is None:
            return Response({"error": "not found"}, status=404)
        result = available_issue_actions(issue, user=request.user)
        payload = {
            "actions": result["actions"],
            "executionId": str(result["execution"].id) if result["execution"] else None,
        }
        from .child_issues import managed_link, pending_card_approvals
        link = managed_link(issue)
        if link is not None:
            # 流程托管的子卡：名下步骤的待确认直接给全，子卡页面就地答复（§8.2）。
            approval = pending_card_approvals(link).order_by("created_at").first()
            payload["pendingApproval"] = _pending_approval_json(approval, request.user) if approval else None
        return Response(payload)

    def post(self, request, slug, project_id, issue_id):
        from plane.db.models import Issue
        from .issue_status_actions import execute_issue_action
        try:
            with transaction.atomic():
                # Serializes same-request retries and concurrent entry actions.
                issue = Issue.objects.select_for_update().get(
                    project__workspace__slug=slug, project_id=project_id, id=issue_id)
                execution = execute_issue_action(
                    issue=issue, user=request.user,
                    action_id=str(request.data.get("actionId") or ""),
                    request_key=str(request.data.get("requestKey") or ""),
                    expected_version=str(request.data.get("expectedVersion") or ""),
                    reason=str(request.data.get("reason") or ""),
                )
            return Response({"executionId": str(execution.id)}, status=201)
        except Issue.DoesNotExist:
            return Response({"error": "not found"}, status=404)
        except TeamDomainError as exc:
            return _error_response(exc)


class WorkItemStatusRepairEndpoint(OrchestrationBaseView):
    """状态修复（issue-workflow-status-design §11）：按冻结流程和节点事实重算一张卡的当前状态。

    自动对账只修活动执行；终态之后的卡片不会被改写。带 ``expectedStateId`` 时，
    卡片若已不在这个状态就拒绝——修复永远基于管理员看到的那张卡。
    """
    project_roles = (PJ_ADMIN, PJ_ADMIN)

    def post(self, request, slug, project_id, issue_id):
        from plane.db.models import Issue
        try:
            with transaction.atomic():
                issue = Issue.objects.select_for_update().get(
                    project__workspace__slug=slug, project_id=project_id, id=issue_id)
                expected = str(request.data.get("expectedStateId") or "")
                if expected and str(issue.state_id or "") != expected:
                    return _error_response(TeamDomainError(
                        "work_item_status_conflict", "The work item is no longer in the status you opened"))
                repaired = repair_issue_status(issue)
        except Issue.DoesNotExist:
            return Response({"error": "not found"}, status=404)
        except TeamDomainError as exc:
            return _error_response(exc)
        return Response({"stateId": str(repaired.state_id), "changed": str(repaired.state_id) != expected}, status=200)


class WorkItemRuntimeEndpoint(OrchestrationBaseView):
    project_roles = (PJ_GUEST, PJ_GUEST)  # 授权声明（default-deny 基类）
    """工作项详情运行时面板（§12.3）：执行摘要 + 结构化时间线，一次给全。

    时间线给结构化事件（kind + 上下文），文案归前端 i18n——修复旧链
    服务端中文硬编码的 i18n 缺口。未绑定（无执行记录）204。
    """

    def get(self, request, slug, project_id, issue_id):
        from .state_machine import TERMINAL_STATUSES
        from django.utils import timezone as dj_tz
        from .models import ExecutionIssueLink
        if ExecutionIssueLink.objects.filter(issue_id=issue_id).exists():
            # 流程创建的子卡没有自己的流程：详情页回到普通评论视图，进度在主工作项里。
            return Response(status=204)
        executions = list(WorkItemExecution.objects.filter(
            binding__project__workspace__slug=slug, binding__project_id=project_id,
            issue_id=issue_id,
        ).select_related("binding", "binding__team", "issue__state").order_by("created_at"))
        if not executions:
            # 已绑定但无执行（历史卡/自动启动失败）：给启动信号而非静默 204
            if ProjectTeamBinding.objects.filter(
                    project_id=project_id, status=ProjectTeamBinding.Status.ACTIVE).exists():
                return Response({"pendingStart": True})
            return Response(status=204)

        # 摘要/当前态取最新一条执行（进行中或最近一次）；历史执行只贡献时间线
        # 段（12-08 执行历史：取消→重跑产生多条执行，全部保留）
        execution = executions[-1]
        team = execution.binding.team
        names = _agent_names_for(team)
        from .execution_members import active_members_json
        active_members = active_members_json(execution)

        # 当前步骤：最新 running 节点，缺省回执行状态（只算最新执行，历史段不进导航）
        definition = _frozen_definition(execution)
        node_names = {n.get("key"): (n.get("name") or n.get("key"))
                      for n in (definition.get("nodes") or [])}
        step = None
        running_node = execution.node_records.exclude(
            status__in=["success", "failed", "skipped", "cancelled"]).order_by("-updated_at").first()
        if running_node is not None:
            step = node_names.get(running_node.node_key, running_node.node_key)
        elif execution.business_status == "waiting_human":
            step = "human"

        # 工件列表：与审批「依据」同一 helper（节点名映射在 helper 内按冻结快照解析）
        artifacts = _artifacts_json(execution)

        can_manage_approvals = _is_workspace_admin(request.user, slug) or team.created_by_id == request.user.id
        pending_qs = execution.approvals.filter(result=BusinessApproval.Result.PENDING)
        if not can_manage_approvals:
            pending_qs = pending_qs.filter(_approval_visible_q(request.user))
        pending_qs = pending_qs.select_related("answered_by").prefetch_related(
            "candidates__user").order_by("created_at").distinct()
        pending = []
        for approval in pending_qs:
            has_candidates = approval.candidates.exists()
            can_answer = (approval.candidates.filter(user=request.user).exists() if has_candidates
                          else ApprovalsEndpoint._user_in_execution_team(request.user.id, approval))
            if can_manage_approvals or can_answer:
                pending.append((approval, can_answer))
        import os
        now = dj_tz.now()
        try:
            queue_warning_seconds = max(1, int(os.environ.get("ORCHESTRATION_QUEUE_WARNING_SECONDS", "60")))
        except (TypeError, ValueError):
            queue_warning_seconds = 60
        active_steps = []
        for rec in execution.node_records.exclude(
            status__in=["success", "failed", "skipped", "cancelled"]).order_by("updated_at"):
            queue_seconds = _executor_queue_seconds(rec, now)
            queue_warning = queue_seconds is not None and queue_seconds >= queue_warning_seconds
            if queue_warning:
                from django.core.cache import cache
                if cache.add(f"orchestration:queue-warning:{rec.id}:{rec.attempt}", True, timeout=3600):
                    logger.warning("orchestration node queue threshold exceeded execution=%s node=%s attempt=%s seconds=%s",
                                   execution.id, rec.node_key, rec.attempt, queue_seconds)
            active_steps.append({
                "key": rec.node_key, "name": node_names.get(rec.node_key, rec.node_key),
                "status": "running" if rec.status == "retrying" else rec.status,
                "startedAt": rec.round_started_at.isoformat() if rec.round_started_at else None,
                "queueSeconds": queue_seconds, "queueWarning": queue_warning,
            })

        # 全历史执行段（12-08 执行历史）：每条执行独立重建时间线，按时间升序。
        # 段内事件复用 _execution_timeline_events（节点名/执行者名按该执行自己的
        # 冻结版本解析，版本切换后旧执行不漂移）
        execution_segments = [
            {
                "id": e.id,
                "index": idx,
                "businessStatus": e.business_status,
                "startedAt": e.created_at.isoformat(),
                "completedAt": e.completed_at.isoformat() if e.completed_at else None,
                "timeline": _execution_timeline_events(e, names),
            }
            for idx, e in enumerate(executions, start=1)
        ]

        duration = None
        if execution.completed_at:
            duration = (execution.completed_at - execution.created_at).total_seconds()
        elif execution.business_status != "queued":
            duration = (dj_tz.now() - execution.created_at).total_seconds()

        return Response({
            "executionId": execution.id,
            "businessStatus": execution.business_status,
            # 工作项状态徽章（与工作项列表同源）
            "issueState": ({"name": execution.issue.state.name, "color": execution.issue.state.color,
                            "group": execution.issue.state.group}
                           if execution.issue.state_id else None),
            "teamId": team.id, "teamName": team.name,
            "activeMembers": active_members,
            "workflowStep": step,
            "durationSeconds": duration,
            "engineRunRef": execution.engine_run_ref,
            "retryable": execution.business_status in TERMINAL_STATUSES,
            "artifacts": artifacts,
            "pendingApprovals": [
                {**_approval_json(a), "canAnswer": can_answer}
                for a, can_answer in pending
            ],
            "canManageApprovals": can_manage_approvals,
            "activeSteps": active_steps,
            # 全历史执行段（12-08）：替代原单执行 timeline；前端按 index 分段渲染，
            # 段间用「第 N 次执行」标记隔开，像聊天一样连续显示完整工作过程
            "executions": execution_segments,
            # 叙事流「排队中」的未来步骤（#3）：流程定义中尚未开始的节点名，
            # 剪枝感知——条件已选淘汰的分支不出现
            "upcomingSteps": _upcoming_steps(execution),
            "childIssues": child_cards_json(execution),
        })

    def post(self, request, slug, project_id, issue_id):
        """取消当前执行（非终态）：置 cancelled + outbox engine.cancel（worker 转投引擎）。"""
        from .state_machine import TERMINAL_STATUSES
        from . import execution as execution_svc
        execution = WorkItemExecution.objects.filter(
            binding__project__workspace__slug=slug, binding__project_id=project_id,
            issue_id=issue_id).order_by("-created_at").first()
        if not execution:
            return Response({"error": "not found"}, status=404)
        if execution.business_status in TERMINAL_STATUSES:
            return Response(error_payload("execution_already_terminal"), status=409)
        execution = execution_svc.cancel_execution(execution=execution)
        return Response({"executionId": execution.id, "businessStatus": execution.business_status})


class WorkItemNodeRetryEndpoint(OrchestrationBaseView):
    project_roles = (PJ_MEMBER, PJ_MEMBER)

    def post(self, request, slug, project_id, issue_id, node_key):
        """在当前执行里重试失败节点；不经过整卡重新启动。"""
        from .reruns import retry_failed_node
        execution = WorkItemExecution.objects.filter(
            binding__project__workspace__slug=slug, binding__project_id=project_id, issue_id=issue_id,
        ).order_by("-created_at").first()
        if execution is None:
            return Response({"error": "not found"}, status=404)
        try:
            execution, operation = retry_failed_node(
                execution=execution, node_key=node_key, requested_by=request.user)
        except TeamDomainError as exc:
            return _error_response(exc)
        return Response({**_execution_json(execution), "rerunId": str(operation.id)})


class StartExecutionEndpoint(OrchestrationBaseView):
    project_roles = (PJ_MEMBER, PJ_MEMBER)  # 授权声明（default-deny 基类）
    def post(self, request, slug, project_id):
        """受控启动：校验 + 冻结上下文 + outbox 启动命令。"""
        from plane.db.models.issue import Issue
        from .models import ProjectTeamBinding
        from . import execution as execution_svc
        issue = Issue.objects.filter(
            project__workspace__slug=slug, project_id=project_id, id=request.data.get("issueId")).first()
        binding = ProjectTeamBinding.objects.filter(
            project__workspace__slug=slug, project_id=project_id,
            status=ProjectTeamBinding.Status.ACTIVE).first()
        if not issue or not binding:
            return Response({"error": "issue or binding not found"}, status=404)
        from .child_issues import managed_link
        if managed_link(issue) is not None:
            # 执行绑定子卡不启动独立主流程：它跟着所属节点走（状态专项设计 §8.2）。
            return Response(error_payload("execution_state_locked"), status=409)
        try:
            # mode：缺省 resume（断点续跑，12-02 定案）；restart=从头执行全部步骤
            # （确认弹窗次要选项）。校验非法值不放大面——非 restart 一律 resume。
            _mode = request.data.get("mode", "resume")
            execution = execution_svc.start_execution(
                issue=issue, binding=binding, user_id=request.user.id,
                mode="restart" if _mode == "restart" else "resume")
            return Response(_execution_json(execution), status=201)
        except TeamDomainError as exc:
            return _error_response(exc)


class EngineEventEndpoint(BaseAPIView):
    """worker → Plane 引擎事件入口（服务令牌鉴权，worker 专用）。"""

    permission_classes = []
    throttle_classes = []

    def post(self, request):
        import os
        import secrets
        expected = os.environ.get("ORCHESTRATION_INTERNAL_TOKEN", "")
        provided = request.headers.get("X-Orchestration-Token", "")
        if not expected or not secrets.compare_digest(expected, provided):
            return Response({"error": "unauthorized"}, status=401)
        from . import execution as execution_svc
        from .state_machine import InvalidTransition
        try:
            result = execution_svc.process_event(
                external_event_id=request.data.get("externalEventId", ""),
                event_type=request.data.get("eventType", ""),
                payload=request.data.get("payload", {}),
            )
            return Response(result)
        except InvalidTransition as exc:
            # 终态执行的迟到事件（agent_ask/engine.terminal 等）：引擎侧可能晚于
            # 取消/失败投递——状态机正确拒绝转移，但这是"预期内的无效事件"，
            # 幂等吞掉返回 skipped，而不是 500（12-02 failed→waiting_human 实证；
            # 同族 11-25 cancelled→failed）
            return Response({"status": "skipped", "reason": str(exc)})


class DagNodeRuntimeBase(BaseAPIView):
    """DAG 运行时回调（令牌鉴权同 EngineEventEndpoint）。"""

    permission_classes = []
    throttle_classes = []

    def _auth(self, request):
        import os
        import secrets
        expected = os.environ.get("ORCHESTRATION_INTERNAL_TOKEN", "")
        return expected and secrets.compare_digest(expected, request.headers.get("X-Orchestration-Token", ""))

    def _execution(self, run_ref: str):
        return WorkItemExecution.objects.filter(engine_run_ref=run_ref).first()

    def _denied(self):
        return Response({"error": "unauthorized"}, status=401)

    @staticmethod
    def _stale_attempt(record, request) -> bool:
        raw = request.data.get("attempt")
        if record is None or raw is None:
            return False
        try:
            return int(raw) < int(record.attempt)
        except (TypeError, ValueError):
            return True

    def _prune_if_unreachable(self, execution, definition: dict, node_key: str) -> bool:
        """剪枝闸门（权威判定在后端，Airflow 只镜像）。

        传感器可能先于 worker 的 PENDING→SKIPPED 剪枝把死分支节点拉起
        （running + 人工节点已建审批）——start/observe 时按已记录分支选择
        复核可达性：不可达则后端直接置 skipped 并作废该节点待审批，
        DAG 轮询到 skipped 走 AirflowSkip 传播。
        """
        from .node_runtime import NodeRuntimeRecord
        from .execution_context import pruned_node_keys
        from .dispatch_state import choice_map
        choices = choice_map(NodeRuntimeRecord.objects.filter(
            execution=execution, status=NodeRuntimeRecord.Status.SUCCESS))
        if node_key not in pruned_node_keys(definition, choices):
            return False
        NodeRuntimeRecord.objects.filter(
            execution=execution, node_key=node_key,
        ).exclude(status=NodeRuntimeRecord.Status.SUCCESS).update(
            status=NodeRuntimeRecord.Status.SKIPPED)
        from .models import BusinessApproval
        from django.utils import timezone
        BusinessApproval.objects.filter(
            execution=execution, node_ref=node_key,
            result=BusinessApproval.Result.PENDING,
        ).update(result=BusinessApproval.Result.SUPERSEDED,
                 reason="该分支已被条件节点剪枝，审批自动作废",
                 answered_at=timezone.now())
        return True


class DagNodeView(DagNodeRuntimeBase):
    def get(self, request, run_ref, node_key):
        if not self._auth(request):
            return self._denied()
        from .node_runtime import NodeRuntimeRecord
        execution = self._execution(run_ref)
        if not execution:
            return Response({"error": "run not found"}, status=404)
        record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_key)
        from .reruns import rerun_blocks_node
        if rerun_blocks_node(execution, node_key):
            return Response(record.view())
        definition = _frozen_definition(execution)
        # 剪枝闸门前置：死分支节点（含已被拉起的竞态残留）observe 即判 skipped
        if self._prune_if_unreachable(execution, definition, node_key):
            record.refresh_from_db()
            return Response(record.view())
        # 人工节点自愈：start 期 handoff 失败遗留（RUNNING 且执行未进等待态）
        # 时在 observe 补投——审批建单不可静默丢失（幂等：已等待仅补单）
        node_type = next((n.get("type") for n in (definition.get("nodes") or [])
                          if n.get("key") == node_key), None)
        if (node_type == "human_approval"
                and record.status in (NodeRuntimeRecord.Status.RUNNING,
                                      NodeRuntimeRecord.Status.WAITING_HUMAN)
                and execution.business_status not in ("completed", "failed", "cancelled")):
            from . import execution as execution_svc
            execution_svc.on_human_handoff(
                execution_id=execution.id, event_id=f"observe:{node_key}:{record.id}",
                member=None, node_ref=node_key)
            execution.refresh_from_db()
            record.refresh_from_db()
        return Response(record.view())


class DagNodeStartView(DagNodeRuntimeBase):
    @transaction.atomic
    def post(self, request, run_ref, node_key):
        from .node_runtime import AttemptReason, NodeRuntimeRecord, snapshot_attempt
        if not self._auth(request):
            return self._denied()
        execution = self._execution(run_ref)
        if not execution:
            return Response({"error": "run not found"}, status=404)
        # 节点状态、审批/命令和状态投影必须原子提交；执行行锁同时防止
        # 并行 start 基于过期节点集合推进状态。
        execution = WorkItemExecution.objects.select_for_update().get(id=execution.id)
        record, _ = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_key)
        from .reruns import rerun_blocks_node
        if rerun_blocks_node(execution, node_key):
            return Response({"accepted": True, "status": NodeRuntimeRecord.Status.PENDING})
        # start 幂等守卫：SUCCESS/CANCELLED 不可复活（终局后 sensor 重试曾把
        # 记录拉回 RUNNING 造成僵尸）。FAILED 允许重试重驱——Airflow
        # RetryPolicy 重打 start 即引擎的重试意志；attempt 用记录级单调自增
        # （不信 Airflow try_number：答复路径旁路重跑与其编号撞车——WB-4004
        # 双线竞态实证），确保每次入队都是全新 pending 命令
        if record.status in (NodeRuntimeRecord.Status.SUCCESS,
                             NodeRuntimeRecord.Status.CANCELLED):
            return Response({"accepted": True, "status": record.status})
        # 等待人工答复同样不可重驱（12-29 生产实证 IMP-97）：节点 waiting_human
        # 且确认卡未答时，引擎重打 start（Airflow 任务重试、sensor 重 poke）必须
        # 原样返回等待——否则会为等待中的步骤再派一轮数字员工，在等待期间重复
        # 执行业务操作，被网关拒绝后还把等待中的步骤误标成失败。答复由作答路径
        # 推进，不依赖 start。没有未答确认卡的 waiting_human 是历史脏状态，
        # 不挡：照常重驱，给它恢复出路。
        if record.status == NodeRuntimeRecord.Status.WAITING_HUMAN:
            from .models import BusinessApproval
            if BusinessApproval.objects.filter(
                    execution=execution, node_ref=node_key,
                    answered_at__isnull=True).exists():
                return Response({"accepted": True, "status": record.status})
        definition = _frozen_definition(execution)
        # 重试上限（B1 2026-11-14 语义分离）：上限只看 failure_retries（失败
        # 自动重派的专用预算）；attempt 是总运行序号（幂等键/线程保鲜），
        # 「提问→答复」重跑推进 attempt 但不占预算、无限次。sensor 收到
        # status=failed 会 raise 结束 run，终结「失败→重试」循环。
        from .execution_context import failure_retry_budget
        _retries = failure_retry_budget(definition, node_key)
        _failed_like = record.status in (NodeRuntimeRecord.Status.FAILED, NodeRuntimeRecord.Status.RETRYING)
        from .dispatch_state import business_completed, dispatch_config, dispatch_state, record_dispatch_attempt
        node = next((n for n in (definition.get("nodes") or [])
                     if n.get("key") == node_key), {})
        dispatch = dispatch_config(node)
        if dispatch and business_completed(record.result):
            # 业务已完成：无论分派失败、worker 重启还是 sensor 重打，都只续分派。
            current_dispatch = dispatch_state(record.result)
            if current_dispatch.get("status") == "success":
                if record.status != NodeRuntimeRecord.Status.SUCCESS:
                    record.status = NodeRuntimeRecord.Status.SUCCESS
                    record.save(update_fields=["status", "updated_at"])
                return Response({"accepted": True, "status": record.status})
            dispatch_failed = current_dispatch.get("status") == "failed" or _failed_like
            dispatch_retries = int(current_dispatch.get("failureRetries") or 0)
            if dispatch_failed and dispatch_retries > _retries:
                if ((current_dispatch.get("error") or {}).get("code") == "branch_unmatched"):
                    from .routing_fallback import open_branch_selection
                    approval = open_branch_selection(execution=execution, node=node)
                    return Response({"accepted": True, "status": "waiting_human", "approvalId": str(approval.id)})
                record.status = NodeRuntimeRecord.Status.FAILED
                record.save(update_fields=["status", "updated_at"])
                return Response({"accepted": True, "status": record.status, "error": "dispatch retries exhausted"})
            if dispatch_failed:
                result = record_dispatch_attempt(record.result, status="running", advance=True)
                # failureRetries 是已经发生的失败次数；投递重试不再次扣减。
                result["dispatch"]["failureRetries"] = dispatch_retries
            else:
                result = record_dispatch_attempt(record.result, status="running")
            dispatch_attempt = result["dispatch"]["attempt"]
            record.status = NodeRuntimeRecord.Status.RUNNING
            record.result = result
            record.save()
            from .tasks import defer_command, node_lock
            # 驳回意见随重派交给重新判断下一步的数字员工。
            defer_command(
                idempotency_key=(
                    f"dispatch_call:{execution.id}:{node_key}:{record.attempt}:{dispatch_attempt}"),
                task_name="orchestration.agent_invoke",
                payload={"executionId": str(execution.id), "nodeKey": node_key,
                         "attempt": dispatch_attempt, "dispatchOnly": True,
                         **({"humanAnswer": record.human_answer} if record.human_answer else {})},
                lock=node_lock(execution.id, node_key))
            from .execution_status import refresh_execution_status
            execution = refresh_execution_status(execution, event_id=request.data.get("eventId", ""))
            return Response({"accepted": True, "status": record.status})
        if _failed_like and record.failure_retries >= _retries:
            # 只有业务恢复使用业务预算；已完成业务的分派恢复已在上方独立处理。
            record.status = NodeRuntimeRecord.Status.FAILED
            record.save(update_fields=["status", "updated_at"])
            return Response({"accepted": True, "status": record.status, "error": "retries exhausted"})
        # 当前 attempt 的命令是否已投递（任意状态——等价旧 outbox 键存在判据，
        # 改查 procrastinate job 表：行完成后仍保留）
        from .tasks import command_exists
        _key_exists = command_exists(f"agent_call:{execution.id}:{node_key}:{record.attempt}")
        if _failed_like or _key_exists:
            if _failed_like:
                record.failure_retries += 1
                # 失败自动重试：快照失败轮（12-07 消息流按轮回放），reason=failure_retry
                snapshot_attempt(record, reason=AttemptReason.FAILURE_RETRY)
            else:
                record.attempt = record.attempt + 1  # 幂等防重（命令已投递），非重跑，不快照
        # 剪枝闸门：条件已选别的分支时 start 直接判 skipped（handoff/命令都不发）
        if self._prune_if_unreachable(execution, definition, node_key):
            record.refresh_from_db()
            return Response({"accepted": True, "status": record.status})
        record.status = NodeRuntimeRecord.Status.RUNNING
        record.last_event_id = request.data.get("eventId", "")
        record.engine_token = str(request.data.get("engineToken") or "")
        # round_started_at 由 worker 真正开工时写入；此处 RUNNING 可能仍在队列等待。
        record.save()
        # 按发布版本 definition 的节点类型分派：人工节点 → handoff（waiting_human
        # + 建待审批）；AI/旧条件节点 → agent.invoke 命令（worker 真调 agwmngr）
        node_type = node.get("type")
        if node_type == "human_approval":
            # 驳回重做期间（上游 AI 节点在跑）不重建审批——否则新审批的
            # 确认内容是旧产出；等上游完成后的下一 poke 再 handoff
            from .node_runtime import NodeRuntimeRecord as _NRR
            _anc, _frontier = set(), {node_key}
            while _frontier:
                _frontier = {e.get("source") for e in (definition.get("edges") or [])
                             if e.get("target") in _frontier}
                _anc |= _frontier
            if _NRR.objects.filter(execution=execution, node_key__in=_anc,
                                   status=_NRR.Status.RUNNING).exists():
                # 回 PENDING：上游完成后 sensor 下一 poke 会重新 POST start
                record.status = NodeRuntimeRecord.Status.PENDING
                record.save(update_fields=["status", "updated_at"])
                return Response({"accepted": True, "status": "pending"})
            from . import execution as execution_svc
            execution = execution_svc.on_human_handoff(
                execution_id=execution.id,
                event_id=request.data.get("eventId") or f"node:{node_key}:{record.attempt}",
                member=None, node_ref=node_key)
        elif node_type == "condition" and node.get("byHuman"):
            # 由审批人选下一步：不调模型，直接发选下一步的确认单。
            from .routing_fallback import open_branch_selection
            open_branch_selection(execution=execution, node=node)
        elif node_type in ("ai", "condition"):
            payload = {"executionId": execution.id, "nodeKey": node_key, "attempt": record.attempt}
            # 人工答复随行（B1）：失败自动重派也带上最近答复——防「答复后偶发
            # 空回复→重派把用户答复丢了」；为空则不带（worker 按无答复处理）。
            if record.human_answer:
                payload["humanAnswer"] = record.human_answer
            from .tasks import defer_command, node_lock
            defer_command(
                idempotency_key=f"agent_call:{execution.id}:{node_key}:{record.attempt}",
                task_name="orchestration.agent_invoke",
                payload=payload, lock=node_lock(execution.id, node_key))
        elif node_type == "tool":
            payload = {"executionId": execution.id, "nodeKey": node_key, "attempt": record.attempt}
            from .tasks import defer_command, node_lock
            defer_command(
                idempotency_key=f"tool_call:{execution.id}:{node_key}:{record.attempt}",
                task_name="orchestration.tool_invoke",
                payload=payload, lock=node_lock(execution.id, node_key))
        from .execution_status import refresh_execution_status
        execution = refresh_execution_status(execution, event_id=request.data.get("eventId", ""))
        return Response({"accepted": True, "status": record.status})


class DagNodeFinishView(DagNodeRuntimeBase):
    def post(self, request, run_ref, node_key):
        if not self._auth(request):
            return self._denied()
        execution = self._execution(run_ref)
        if not execution:
            return Response({"error": "run not found"}, status=404)
        from .node_lifecycle import finish_node
        return Response(finish_node(
            execution=execution, node_key=node_key,
            attempt=request.data.get("attempt"), result=request.data.get("result") or {}))


class DagNodeFailView(DagNodeRuntimeBase):
    def post(self, request, run_ref, node_key):
        if not self._auth(request):
            return self._denied()
        execution = self._execution(run_ref)
        if not execution:
            return Response({"error": "run not found"}, status=404)
        from .node_lifecycle import fail_node
        return Response(fail_node(
            execution=execution, node_key=node_key,
            attempt=request.data.get("attempt"), result=request.data.get("result") or {},
            event_id=str(request.data.get("eventId") or ""),
            engine_token=str(request.data.get("engineToken") or "")))

class ExecutionSupplementsView(BaseAPIView):
    """执行中补料自取接口（C8-B，steering 一期）。

    permission_classes/throttle_classes 置空——签名即鉴权（调用方是
    agent，无会话）。

    `GET /api/internal/executions/{execution_id}/supplements/?after=<ISO>&exp=<unix>&sig=<hmac>`

    - 鉴权：短期签名（supplement_access.verify，共享 token 不出平台）；
      不用 X-Orchestration-Token——那个是 worker↔API 的固定凭证，不能进
      prompt 交给模型（G4）。
    - 返回 after 之后的人工补充（结构化单条；防注入语义由 prompt 纪律承担）。
    - after 缺省为执行创建时刻（首次自取即全量节点期内补充）。
    """

    permission_classes = []
    throttle_classes = []

    def get(self, request, execution_id):
        from .supplement_access import verify_supplement_access, supplement_entries
        if not verify_supplement_access(
                execution_id, request.GET.get("exp"), request.GET.get("sig")):
            return Response({"error": "invalid or expired signature"}, status=403)
        execution = WorkItemExecution.objects.filter(id=execution_id).select_related("issue").first()
        if not execution:
            return Response({"error": "execution not found"}, status=404)
        after = None
        raw_after = (request.GET.get("after") or "").strip()
        if raw_after:
            from django.utils.dateparse import parse_datetime
            # 时区偏移的 '+' 在 query 里会裸传成空格（未编码形态），先还原
            after = parse_datetime(raw_after.replace(" ", "+"))
            if after is None:
                return Response({"error": "invalid after (ISO 8601 expected)"}, status=400)
        items = supplement_entries(execution.issue, after_dt=after)
        return Response({"supplements": items, "hasNew": bool(items)})


# ---------------------------------------------------------------- 平台工具（in-turn 求助/补料，11-25 终态设计）

def _load_grant(ticket: str):
    """票据解析（fail-closed：过期即拒，不静默降级）。"""
    from django.utils import timezone as dj_tz
    from .models import PlatformToolGrant
    grant = (PlatformToolGrant.objects
             .select_related("execution", "execution__issue", "execution__issue__project")
             .filter(ticket=ticket).first())
    if grant is None or grant.expires_at < dj_tz.now():
        return None
    return grant


def _execution_ended(grant) -> bool:
    """票据对应的执行已取消、失败或完成——持这张票据的这一轮一定是迟到的。

    取消只在库里做标记，正在跑的数字员工由停机看门狗中止（并行执行设计
    §6.5）；中止到达前它仍可能带着有效票据调平台工具。票据本身没过期，所以
    不能靠过期拦截：这里是平台侧的关门——已结束的执行不再登记求助、不再收
    产出文件、不再提供补料（12-28 生产实证：取消后仍成功调用了补料查询、
    求助登记抛 500）。
    """
    from .state_machine import TERMINAL_STATUSES
    return grant.execution.business_status in TERMINAL_STATUSES


def _ended_response():
    from plane.errors import error_payload
    return Response(error_payload("execution_already_terminal"), status=409)


class PlatformToolsAuthMixin:
    """平台工具服务（MCP）→ Plane 内部端点的共享鉴权（同 supplements 口径）。"""

    permission_classes = []
    throttle_classes = []

    def _auth(self, request):
        import os
        import secrets
        expected = os.environ.get("ORCHESTRATION_INTERNAL_TOKEN", "")
        return expected and secrets.compare_digest(expected, request.headers.get("X-Orchestration-Token", ""))


class PlatformAskRegisterView(PlatformToolsAuthMixin, BaseAPIView):
    """POST /api/internal/platform-tools/ask/ —— in-turn 求助注册。

    ask-mcp 收到 agent 的 request_human_input 调用后凭票据登记：复用
    on_agent_ask（waiting_human + 建审批 + 节点状态同步），审批标 in_turn。
    幂等：同节点已有 pending 审批时 on_agent_ask 自身保证不重建，并返回
    duplicate + 已有问题（ask-mcp 透出给模型，防重复提问）。
    答复路径（2026-12-10 defer 正式化）：作答端点触发同节点重跑
    （attempt+1，答复 + 上一轮进度注入 prompt）。
    """

    def post(self, request):
        if not self._auth(request):
            return Response({"error": "unauthorized"}, status=401)
        grant = _load_grant(str(request.data.get("ticket") or ""))
        if grant is None:
            return Response({"error": "invalid or expired ticket"}, status=403)
        if _execution_ended(grant):
            return _ended_response()
        question = str(request.data.get("question") or "").strip()
        if not question:
            return Response({"error": "question required"}, status=400)
        options = request.data.get("options")
        options = [
            o if isinstance(o, dict) else {"label": str(o)}
            for o in (options if isinstance(options, list) else [])
        ][:6]
        from . import execution as execution_svc
        from .models import BusinessApproval
        # 幂等读在 on_agent_ask 之前：已有 pending 时新问题不重建卡片，
        # 把已有问题带回去让模型停口（否则第二个问题会静默丢失）
        _existing = (BusinessApproval.objects.filter(
            execution_id=str(grant.execution_id), node_ref=grant.node_key,
            result=BusinessApproval.Result.PENDING).order_by("-created_at").first())
        execution = execution_svc.on_agent_ask(
            execution_id=str(grant.execution_id), event_id=f"asktool:{grant.ticket}",
            node_ref=grant.node_key, question=question,
            options=options or None, free_text=bool(request.data.get("free_text", True)))
        # in-turn 标记：工具路径求助的兜底信号（前端 agentAsk 判据的
        # fallback，execution-message-stream 按节点类型为主判据）
        execution.approvals.filter(node_ref=grant.node_key, in_turn=False,
                                   result="pending").update(in_turn=True)
        if _existing is not None:
            return Response({"approvalRegistered": True, "duplicate": True,
                             "existingQuestion": _existing.question})
        return Response({"approvalRegistered": True})


class PlatformAskStatusView(PlatformToolsAuthMixin, BaseAPIView):
    """GET /api/internal/platform-tools/ask/<ticket>/ —— 求助状态查询。

    2026-12-10 defer 正式化后 ask-mcp 不再轮询（登记即返回）；本端点为
    旧版工具实例保留，待全量升级后下线（backlog）。answered 返回答复全文（含附件
    解析文本，与重跑注入的 human_answer 同源）；无审批（未注册过/已被
    终态收口）返回 none——调用方按「本轮无求助」处理。
    """

    def get(self, request, ticket):
        if not self._auth(request):
            return Response({"error": "unauthorized"}, status=401)
        grant = _load_grant(ticket)
        if grant is None:
            return Response({"error": "invalid or expired ticket"}, status=403)
        from .models import BusinessApproval
        approval = (grant.execution.approvals.filter(node_ref=grant.node_key)
                    .order_by("-created_at").first())
        if approval is None:
            return Response({"status": "none"})
        if approval.result == BusinessApproval.Result.PENDING:
            return Response({"status": "pending"})
        # 答复组装：结论 + 自由文本理由 + 附件解析（与 human_answer 注入同源）
        from .execution_context import answer_attachment_results
        merged = [str(a) for a in (approval.attachment_ids or [])]
        blocks, _ = answer_attachment_results(
            merged, workspace_id=grant.execution.binding.project.workspace_id)
        answer = f"[{approval.result}] {approval.reason or ''}".strip()
        if blocks:
            answer += "\n" + "\n".join(blocks)
        return Response({"status": "answered", "result": approval.result, "answer": answer[:20000]})


class PlatformSupplementsByTicketView(PlatformToolsAuthMixin, BaseAPIView):
    """GET /api/internal/platform-tools/supplements/<ticket>/ —— 补料查询（票据）。

    与 supplements 签名 URL 同源数据（supplement_entries），差异仅在鉴权
    （短票据查表替代长 URL 签名）与 after（票据创建时刻即节点开工时刻）。
    """

    def get(self, request, ticket):
        if not self._auth(request):
            return Response({"error": "unauthorized"}, status=401)
        grant = _load_grant(ticket)
        if grant is None:
            return Response({"error": "invalid or expired ticket"}, status=403)
        if _execution_ended(grant):
            return _ended_response()
        from .supplement_access import supplement_entries
        entries = supplement_entries(grant.execution.issue, after_dt=grant.created_at)
        return Response({"supplements": entries, "hasNew": bool(entries)})


# ---------------------------------------------------------------- agent 产出文件（attachment-url-pipeline §三）

# upload_file 服务端限制（attachment-url-pipeline §6.2）：大小/类型/文本校验在
# 工具进程前置，服务端同规则复检——内部端点也不裸奔（票据泄露时止损面受限）。
# 文本类文件原样落盘；format=xlsx 时请求体是 CSV 文本，服务端转换成真正的
# Excel（真正的 xlsx 是 zip 压缩包，模型产不出字节——内容由模型给、文件由
# 程序生成，见 xlsx_convert 模块说明；复杂文件仍须沙箱方案，见 backlog）。
#
# 上限 5MB 与平台请求体上限（FILE_SIZE_LIMIT，默认 5MB）同值：工具原样传文件
# 字节、不做 base64，所以文件上限就是请求体上限；若部署把 FILE_SIZE_LIMIT 调低，
# 请求体上限先生效（中间件回 413 REQUEST_BODY_TOO_LARGE，工具原样回传原因）。
# xlsx 转换结果同样复检 5MB（openpyxl 压缩后一般远小于源文本，但仍要防超限）。
UPLOAD_MAX_BYTES = 5 * 1024 * 1024
UPLOAD_FILENAME_HEADER = "X-Orchestration-Filename"
UPLOAD_TICKET_HEADER = "X-Orchestration-Ticket"
UPLOAD_FORMAT_HEADER = "X-Orchestration-Format"
UPLOAD_FORMAT_TEXT = "text"
UPLOAD_FORMAT_XLSX = "xlsx"
# 与 document_parsing 按文本读取的扩展名一致（上传与读取同一份类型口径）
UPLOAD_EXT_WHITELIST = {"csv", "txt", "md", "markdown", "json", "xml", "html", "htm", "log", "yaml", "yml"}


class UploadRejected(Exception):
    """xlsx 转换路径的拒绝（message 即服务端拒绝原因码，经工具回传数字员工）。"""


class PlatformAttachmentReadView(PlatformToolsAuthMixin, BaseAPIView):
    """内部附件取件：内部密钥 + file_id，不做附件资源级归属鉴权。

    新版工具走 POST JSON；旧 GET 在工具升级期间保留，ticket 参数直接忽略。
    两个入口共用同一读取逻辑，正常用户的登录态下载权限不受影响。
    """

    READ_CHUNK = 50_000

    @staticmethod
    def _offset(value) -> int:
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _not_found(asset_id: str = ""):
        if asset_id:
            logger.info("attachment read rejected: tool=read_attachment file_id=%s reason=unavailable", asset_id)
        return Response({
            "error": "not_found_or_unavailable",
            "message": "文件编号不存在或文件不可用，请从附件清单原样复制 file_id",
        }, status=404)

    def get(self, request, file_id):
        # 旧工具兼容：ticket 不再解析，也不再做执行/工作项/上下游归属校验。
        return self._read(request, file_id, request.query_params.get("offset"))

    def post(self, request):
        return self._read(request, request.data.get("file_id"), request.data.get("offset"))

    def _read(self, request, file_id, raw_offset):
        if not self._auth(request):
            return Response({"error": "unauthorized"}, status=401)

        import uuid
        from django.core.files.storage import default_storage
        from plane.db.models import FileAsset
        from plane.utils.exception_logger import log_exception

        raw_file_id = str(file_id or "").strip()
        if not raw_file_id:
            return Response({"error": "file_id_required",
                             "message": "请带上附件清单里的文件编号 file_id"}, status=400)
        try:
            asset_uuid = uuid.UUID(raw_file_id)
        except (ValueError, TypeError, AttributeError):
            # 未通过格式校验的原始输入不写日志，避免日志注入和无界字符串。
            return self._not_found()
        normalized_id = str(asset_uuid)
        asset = FileAsset.objects.filter(
            id=asset_uuid, is_uploaded=True, is_deleted=False).first()
        if asset is None:
            return self._not_found(normalized_id)
        filename = (asset.attributes or {}).get("name") or asset.asset.name.rsplit("/", 1)[-1]

        try:
            with default_storage.open(asset.asset.name, "rb") as f:
                data = f.read()
        except Exception as e:
            log_exception(e)
            return Response({"error": "storage_error",
                             "message": f"文件《{filename}》读取失败（存储异常）。"
                                        "可向用户求助或标注缺件继续，不要凭空补数据"},
                            status=500)

        from document_parsing import parse_attachment_bytes
        try:
            full_text = parse_attachment_bytes(filename, data)
        except Exception as e:
            log_exception(e)
            return Response({"error": "unparsable_format",
                             "message": f"文件《{filename}》是暂不支持解析的格式，无法提供正文"},
                            status=415)

        import mimetypes
        offset = self._offset(raw_offset)
        text = full_text[offset:offset + self.READ_CHUNK]
        next_offset = (offset + self.READ_CHUNK) if offset + self.READ_CHUNK < len(full_text) else None
        return Response({
            "file_id": normalized_id, "filename": filename,
            "mime": mimetypes.guess_type(filename)[0] or "", "size": int(asset.size or len(data)),
            "total_chars": len(full_text), "offset": offset,
            "text": text, "truncated": next_offset is not None, "next_offset": next_offset,
        })


class PlatformUploadView(PlatformToolsAuthMixin, BaseAPIView):
    """POST /api/internal/platform-tools/uploads/ —— agent 产出文件上传。

    upload_file 工具（platform-tools-mcp）凭票据上传：票据即归属（绑执行
    +节点，fail-closed 过期拒），服务端落 minio `agent-output/` 前缀并建
    FileAsset（entity_type=ISSUE_ATTACHMENT，attributes 带 agent_generated
    元数据）——卡片附件区与登录态下载链路复用现有机制，不另开下载端点。

    请求体就是文件的 UTF-8 字节（Content-Type: text/plain），文件名与票据走
    请求头——不做 base64（膨胀 1/3，会被平台请求体上限先拦下）。
    X-Orchestration-Format：text（默认，文本文件原样落盘）或 xlsx（请求体为
    CSV 文本，服务端转换成 Excel 后落盘，文件名必须是 .xlsx）。内容必须是
    合法 UTF-8 文本。
    """

    def post(self, request):
        if not self._auth(request):
            return Response({"error": "unauthorized"}, status=401)
        if (request.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "text/plain":
            return Response({"error": "content type must be text/plain"}, status=415)
        from urllib.parse import unquote
        grant = _load_grant(str(request.headers.get(UPLOAD_TICKET_HEADER) or "").strip())
        if grant is None:
            return Response({"error": "invalid or expired ticket"}, status=403)
        if _execution_ended(grant):
            return _ended_response()

        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from plane.db.models import FileAsset
        from plane.utils.path_validator import sanitize_filename
        from .execution_context import frozen_definition

        filename = sanitize_filename(unquote(str(request.headers.get(UPLOAD_FILENAME_HEADER) or "")))
        if not filename:
            return Response({"error": "filename required"}, status=400)
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        fmt = (request.headers.get(UPLOAD_FORMAT_HEADER) or UPLOAD_FORMAT_TEXT).strip().lower()
        if fmt == UPLOAD_FORMAT_XLSX:
            if ext != "xlsx":
                return Response({"error": "xlsx format requires a .xlsx filename"}, status=400)
        elif fmt != UPLOAD_FORMAT_TEXT:
            return Response({"error": "unsupported format"}, status=400)
        if fmt == UPLOAD_FORMAT_TEXT and ext not in UPLOAD_EXT_WHITELIST:
            return Response({"error": "unsupported file type"}, status=400)
        # 超过平台请求体上限的请求到不了这里（中间件已回 413）；这里是端点自身的复检
        data = request.body
        if not data:
            return Response({"error": "empty file"}, status=400)
        if len(data) > UPLOAD_MAX_BYTES:
            return Response({"error": "file too large"}, status=400)
        # 内容必须是合法 UTF-8 文本——工具传的就是明文，正常必过；不过即调用方有误，
        # 明确拒绝而不是落一个坏文件（原因经工具原样回传给数字员工）
        try:
            data.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return Response({"error": "content is not utf-8 text"}, status=400)
        if fmt == UPLOAD_FORMAT_XLSX:
            try:
                data = self._to_xlsx(data, filename)
            except UploadRejected as e:
                return Response({"error": str(e)}, status=400)

        execution = grant.execution
        # 存储路径（§3.3）：agent-output/{exec}/{node}/{filename}；同名追加序号
        base_dir = f"agent-output/{execution.id}/{grant.node_key}"
        stored_name = f"{base_dir}/{filename}"
        n = 2
        while default_storage.exists(stored_name):
            stem = filename.rsplit(".", 1)[0]
            stored_name = f"{base_dir}/{stem}({n}).{ext}" if "." in filename else f"{base_dir}/{filename}({n})"
            n += 1
        saved = default_storage.save(stored_name, ContentFile(data))

        node_name = next(
            (str(nd.get("name") or "") for nd in (frozen_definition(execution).get("nodes") or [])
             if nd.get("key") == grant.node_key), "")
        asset = FileAsset.objects.create(
            workspace_id=execution.issue.project.workspace_id,
            project_id=execution.issue.project_id,
            issue=execution.issue,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
            attributes={
                "agent_generated": True,
                "execution_id": str(execution.id),
                "node_key": grant.node_key,
                "node_name": node_name,
                "name": filename,
            },
            asset=saved, size=len(data), is_uploaded=True,
            created_by_id=execution.issue.project.created_by_id,
        )
        return Response({"filename": filename, "size": len(data), "file_id": str(asset.id),
                         "download_path": asset.asset_url})

    @staticmethod
    def _to_xlsx(data: bytes, filename: str) -> bytes:
        """CSV 文本 → Excel 字节；拒绝原因经工具原样回传给数字员工。"""
        from .xlsx_convert import SheetTitleError, TableTooLarge, csv_to_xlsx_bytes

        stem = filename.rsplit(".", 1)[0] if "." in filename else filename
        try:
            converted = csv_to_xlsx_bytes(data.decode("utf-8"), stem)
        except TableTooLarge as e:
            raise UploadRejected(str(e)) from e
        except SheetTitleError as e:
            raise UploadRejected("invalid sheet title") from e
        except ValueError as e:
            if str(e) == "empty table":
                raise UploadRejected("empty file") from e
            raise UploadRejected("invalid csv content") from e
        if len(converted) > UPLOAD_MAX_BYTES:
            raise UploadRejected("file too large")
        return converted
