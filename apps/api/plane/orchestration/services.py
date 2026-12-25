# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""团队域服务层（阶段 2′）——权限矩阵/配额/生命周期守卫。

语义来源（等价性清单 §1 + 校验链清单 §1 团队段，2026-10-19 全员自建设计 §1.2）：
- 成员可自建团队（配额内，draft 起步，created_by 落库）
- 创建者管理自己的团队；workspace 管理员全权且 bypass 配额
- 他人团队写操作拒绝；归档仅管理员；活跃团队至少一名启用成员
- 上架（active）前置：≥1 启用成员
"""

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q

from .models import AgentTeam, AgentTeamMember

DEFAULT_TEAM_QUOTA = 5


class TeamDomainError(Exception):
    """业务错误（错误面设计 §3.1：只收注册码，状态/动作/可见性从注册表查）。

    构造：TeamDomainError("<registry_code>"[, message])——message 缺省取注册表
    英文排障默认文本，带上下文（节点名等）时覆盖。注册表外的码在构造即
    KeyError（契约违规尽早爆，CI 契约测试兜底）。
    """

    def __init__(self, code: str, message: str | None = None):
        from plane.errors import spec
        s = spec(code)  # 未注册码 → KeyError（fail-loud，不静默落 unknown）
        msg = message if message is not None else s.detail
        super().__init__(msg)
        self.status = s.http_status
        self.code = code
        self.message = msg
        self.user_action = s.user_action
        self.retryable = s.retryable


def _quota() -> int:
    from django.conf import settings
    return int(getattr(settings, "ORCHESTRATION_TEAM_QUOTA", DEFAULT_TEAM_QUOTA))


def _require_manage(team: AgentTeam, user_id, is_admin: bool) -> None:
    """权限谓词（团队管理）：管理员 or 创建者；否则 403（AGENT_TEAM_FORBIDDEN）。

    只用于团队自身管理（改名/归档/名册）；绑定域见 _require_bind。
    """
    if is_admin:
        return
    if team.created_by_id != user_id:
        raise TeamDomainError("agent_team_forbidden", "Only the creator or an admin can manage this team")


def _require_bind() -> None:
    """权限谓词（绑定域，2026-11-03 定案）：工作区成员即可绑任意 active 团队。

    沿用 v1 定案「绑定端点权限 team:bind→task:manage（建项目即绑定已成常规
    动作）」——选执行方≠管理团队；视图层已按工作区 slug 圈定 + 认证，此处无需
    额外校验（保留函数位以显式区分权限档位与演进余地）。
    """


def create_team(*, workspace_id: str, user_id, is_admin: bool, name: str, objective: str = "") -> AgentTeam:
    name = (name or "").strip()
    if not name:
        raise TeamDomainError("agent_team_name_required", "Team name is required")
    if not is_admin:
        # 配额（管理员 bypass；只数自己创建的非归档团队）
        active = AgentTeam.objects.filter(
            workspace_id=workspace_id, created_by_id=user_id
        ).exclude(status=AgentTeam.Status.ARCHIVED).count()
        if active >= _quota():
            raise TeamDomainError("agent_team_quota_exceeded", f"Team quota ({_quota()}) reached")
    try:
        return AgentTeam.objects.create(
            workspace_id=workspace_id, created_by_id=user_id, name=name,
            objective=objective, status=AgentTeam.Status.DRAFT,
        )
    except IntegrityError:
        raise TeamDomainError("agent_team_name_conflict", "Team name already exists in this workspace")


def update_team(*, team: AgentTeam, user_id, is_admin: bool, name: str | None = None, objective: str | None = None) -> AgentTeam:
    if team.status == AgentTeam.Status.ARCHIVED:
        raise TeamDomainError("agent_team_archived_immutable", "Archived teams are immutable")
    _require_manage(team, user_id, is_admin)
    if name is not None and name.strip() and name.strip() != team.name:
        team.name = name.strip()
    if objective is not None:
        team.objective = objective
    try:
        team.save()
    except IntegrityError:
        raise TeamDomainError("agent_team_name_conflict", "Team name already exists in this workspace")
    return team


def activate_team(*, team: AgentTeam, user_id, is_admin: bool) -> AgentTeam:
    _require_manage(team, user_id, is_admin)
    if team.status == AgentTeam.Status.ARCHIVED:
        raise TeamDomainError("agent_team_archived_immutable", "Archived teams are immutable")
    if not team.members.filter(enabled=True).exists():
        raise TeamDomainError("agent_team_empty", "An active team requires at least one enabled member")
    team.status = AgentTeam.Status.ACTIVE
    team.save(update_fields=["status", "updated_at"])
    return team


def archive_team(*, team: AgentTeam, is_admin: bool) -> AgentTeam:
    # 归档仅管理员（设计 §1.2）
    if not is_admin:
        raise TeamDomainError("agent_team_archive_forbidden", "Only admins can archive teams")
    team.status = AgentTeam.Status.ARCHIVED
    team.save(update_fields=["status", "updated_at"])
    return team


def add_member(*, team: AgentTeam, user_id, is_admin: bool, kind: str, role: str,
               user_ref=None, agent_definition_id: str = "", capabilities=None, sequence: int = 1) -> AgentTeamMember:
    _require_manage(team, user_id, is_admin)
    if team.status == AgentTeam.Status.ARCHIVED:
        raise TeamDomainError("agent_team_archived_immutable", "Archived teams are immutable")
    if kind == AgentTeamMember.Kind.HUMAN and user_ref is None:
        raise TeamDomainError("agent_team_member_ref_required", "Human member requires a user reference")
    if kind == AgentTeamMember.Kind.AGENT and not agent_definition_id:
        raise TeamDomainError("agent_team_member_ref_required", "Agent member requires an agent definition reference")
    try:
        with transaction.atomic():
            return AgentTeamMember.objects.create(
                team=team, kind=kind, user_id=user_ref if kind == AgentTeamMember.Kind.HUMAN else None,
                agent_definition_id=agent_definition_id if kind == AgentTeamMember.Kind.AGENT else "",
                role=role, capabilities=capabilities or [], sequence=sequence, enabled=True,
            )
    except IntegrityError:
        raise TeamDomainError("agent_team_member_conflict", "Member already exists in this team")


def update_member(*, team: AgentTeam, member: AgentTeamMember, user_id, is_admin: bool, **values) -> AgentTeamMember:
    _require_manage(team, user_id, is_admin)
    enabled = values.get("enabled", member.enabled)
    if (
        team.status == AgentTeam.Status.ACTIVE
        and member.enabled
        and enabled is False
        and team.members.filter(enabled=True).count() == 1
    ):
        # 末位启用成员防护（走查发现①：旧系统无测试，此处按等价性清单补）
        raise TeamDomainError("agent_team_empty", "An active team requires at least one enabled member")
    for field in ("role", "capabilities", "sequence"):
        if field in values and values[field] is not None:
            setattr(member, field, values[field])
    member.enabled = enabled
    member.save()
    return member


def remove_member(*, team: AgentTeam, member: AgentTeamMember, user_id, is_admin: bool) -> None:
    _require_manage(team, user_id, is_admin)
    if team.status == AgentTeam.Status.ACTIVE and member.enabled and team.members.filter(enabled=True).count() == 1:
        raise TeamDomainError("agent_team_empty", "An active team requires at least one enabled member")
    member.delete()


# ---------------------------------------------------------------- 绑定域

"""绑定校验链（校验链清单 §1，顺序即暴露顺序，不得调换）：

PROJECT_INACTIVE → AGENT_TEAM_NOT_FOUND → AGENT_TEAM_INACTIVE
→ PROJECT_TEAM_BINDING_CONFLICT → WORKFLOW_VERSION_NOT_FOUND
→ WORKFLOW_VERSION_NOT_PUBLISHED → 引擎连接（发布期 env 未配置直接异常承载，2026-12-04 注释考古修正：不再引用未实现的码）
"""

from .models import ProjectTeamBinding, WorkflowVersion


def _validate_version_roster(version: "WorkflowVersion", team: AgentTeam) -> None:
    """名册校验（成员收敛 §3.1）：发布版本节点引用 ⊆ 团队 enabled 成员。

    挂载/升级与启动两处复用；顺序先 agent 后 approver（与校验链暴露顺序一致）。
    """
    nodes = ((version.definition or {}).get("nodes") or [])
    agent_ids = set(
        team.members.filter(kind=AgentTeamMember.Kind.AGENT, enabled=True)
        .values_list("agent_definition_id", flat=True))
    human_ids = set(
        team.members.filter(kind=AgentTeamMember.Kind.HUMAN, enabled=True)
        .values_list("user_id", flat=True))
    from .issue_state_sync import approver_user_ids_of
    for node in nodes:
        dispatch = node.get("dispatch") or {}
        if dispatch:
            dispatch_approvers = dispatch.get("approverUserIds") or []
            if any(str(u) not in {str(v) for v in human_ids} for u in dispatch_approvers):
                raise TeamDomainError(
                    "workflow_approver_not_in_team",
                    f"Node '{node.get('name') or node.get('key')}' references a dispatch approver outside the team roster")
            dispatch_expert = dispatch.get("expertId") or ""
            if (dispatch_expert and dispatch_expert not in agent_ids
                    and not dispatch.get("internalRouter")):
                raise TeamDomainError(
                    "workflow_agent_not_in_team",
                    f"Node '{node.get('name') or node.get('key')}' references a dispatch agent outside the team roster")
        if node.get("type") in ("ai", "condition"):
            dispatch_approvers = approver_user_ids_of(node) if node.get("type") == "condition" else []
            if any(str(u) not in {str(v) for v in human_ids} for u in dispatch_approvers):
                raise TeamDomainError(
                    "workflow_approver_not_in_team",
                    f"Node '{node.get('name') or node.get('key')}' references an approver outside the team roster")
            if node.get("type") == "condition" and node.get("byHuman"):
                # 由审批人选下一步：不调模型，没有判断员工可校验。
                continue
            expert = node.get("expertId") or ""
            if node.get("type") == "condition" and not expert and not node.get("internalRouter"):
                raise TeamDomainError("workflow_node_invalid", f"Condition node '{node.get('name') or node.get('key')}' requires an agent")
            if expert and expert not in agent_ids and not node.get("internalRouter"):
                raise TeamDomainError("workflow_agent_not_in_team", f"Node '{node.get('name') or node.get('key')}' references an agent outside the team roster")
        elif node.get("type") == "human_approval":
            approvers = approver_user_ids_of(node)
            if any(str(u) not in {str(v) for v in human_ids} for u in approvers):
                raise TeamDomainError("workflow_approver_not_in_team", f"Node '{node.get('name') or node.get('key')}' references an approver outside the team roster")
            if not approvers and not human_ids:
                raise TeamDomainError(
                    "workflow_approver_unavailable",
                    f"Node '{node.get('name') or node.get('key')}' has no eligible human responder")


def bind_project(*, project, team: AgentTeam, user_id, is_admin: bool,
                 workflow_version: WorkflowVersion | None = None) -> ProjectTeamBinding:
    """两步绑定第一步：绑团队（成员收敛时序 §3.1，workflow_version 可后挂）。

    兼容旧调用：显式传版本时仍就地校验并落库（等价原单步绑定）。
    """
    _require_bind()
    if team.workspace_id != project.workspace_id:
        raise TeamDomainError("agent_team_not_found", "Team not found in this workspace")
    if team.status != AgentTeam.Status.ACTIVE:
        raise TeamDomainError("agent_team_inactive", "Team is not active")
    if ProjectTeamBinding.objects.filter(project=project, status=ProjectTeamBinding.Status.ACTIVE).exists():
        raise TeamDomainError("project_team_binding_conflict", "Project already has an active team binding")
    if workflow_version is not None:
        if workflow_version.workflow.project_id != project.id:
            raise TeamDomainError("workflow_version_not_found", "Workflow version not found for this project")
        if workflow_version.status != WorkflowVersion.Status.PUBLISHED:
            raise TeamDomainError("workflow_version_not_published", "Workflow version is not published")
        _require_states_available(workflow_version)
    try:
        with transaction.atomic():
            return ProjectTeamBinding.objects.create(
                project=project, team=team, workflow_version=workflow_version,
                status=ProjectTeamBinding.Status.ACTIVE,
            )
    except IntegrityError:
        # partial unique 兜底：并发下另一条活跃绑定先落库
        raise TeamDomainError("project_team_binding_conflict", "Project already has an active team binding")


def _require_states_available(version: WorkflowVersion) -> None:
    """绑定一个版本前确认它引用的状态都还在用：已归档或已删除的状态不能再被绑回来。"""
    from plane.db.models import State
    from plane.services.state import STATE_REFERENCE_FIELDS
    ids = set()

    def collect(node_dict):
        if isinstance(node_dict, dict):
            for key, value in node_dict.items():
                if key in STATE_REFERENCE_FIELDS and value:
                    ids.add(str(value))
                else:
                    collect(value)
        elif isinstance(node_dict, list):
            for value in node_dict:
                collect(value)

    collect(version.definition or {})
    if ids and State.all_objects.filter(id__in=ids, archived_at__isnull=False).exists():
        raise TeamDomainError("state_archived", "This workflow version uses a status that has been archived")


def upgrade_binding(*, binding: ProjectTeamBinding, user_id, is_admin: bool,
                    workflow_version: WorkflowVersion) -> ProjectTeamBinding:
    """挂载/切换发布版本（两步绑定第二步；显式改引用，不自动跟随）。

    权限与绑定同档（_require_bind）：项目级执行配置动作，普通成员建项目
    绑定团队后必须能自挂流程，否则死锁（团队创建者≠项目创建者）。
    """
    _require_bind()
    if binding.status != ProjectTeamBinding.Status.ACTIVE:
        raise TeamDomainError("project_team_binding_not_found", "No active binding")
    if workflow_version.workflow.project_id != binding.project_id:
        raise TeamDomainError("workflow_version_not_found", "Workflow version not found for this project")
    if workflow_version.status != WorkflowVersion.Status.PUBLISHED:
        raise TeamDomainError("workflow_version_not_published", "Workflow version is not published")
    _validate_version_roster(workflow_version, binding.team)  # 成员收敛 §3.1 主闸门
    _require_states_available(workflow_version)
    binding.workflow_version = workflow_version
    binding.save(update_fields=["workflow_version", "updated_at"])
    return binding
