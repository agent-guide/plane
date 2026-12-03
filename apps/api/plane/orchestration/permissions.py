# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""编排域授权基类（default-deny，2026-12-03 越权治理批 1）。

背景：编排域 29 个端点曾 0 个权限声明（团队概览向非项目成员泄露项目/动态
实证）。业界规范是 default-deny：**不声明 = 拒绝**，而不是 Plane 上游
「@allow_permission 可选装饰器」的 default-open（忘了挂 = 裸奔）。

用法（编排域用户态端点一律继承 OrchestrationBaseView 并声明作用域）：

    class TeamsEndpoint(OrchestrationBaseView):
        workspace_roles = (WS_MEMBER, WS_ADMIN)   # (读角色, 写角色)

    class ProjectWorkflowsEndpoint(OrchestrationBaseView):
        project_roles = (PJ_GUEST, PJ_MEMBER)     # 项目成员门（URL 含 project_id）

    class PlatformConnectionsEndpoint(OrchestrationBaseView):
        authenticated_only = True                 # 全局目录（无工作区上下文，无秘密）

不继承本基类 = 不受 default-deny 保护，只允许 internal 端点（独立 token/
签名鉴权）——tests/test_permission_meta.py 用元测试守卫这一纪律。
"""

from rest_framework.permissions import BasePermission

from plane.app.views import BaseAPIView
from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import ProjectMember

# 角色常量（与 WorkspaceMember/ProjectMember.ROLE_CHOICES 同源：20/15/5）
WS_ADMIN, WS_MEMBER, WS_GUEST = 20, 15, 5
PJ_ADMIN, PJ_MEMBER, PJ_GUEST = 20, 15, 5

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _workspace_role(user, slug) -> int | None:
    """请求用户在该工作区的角色；非成员返回 None（拒绝由调用方决定）。

    工作区 owner 恒为 Admin（不变量：创建者即管理员，不依赖 WorkspaceMember
    行存在——部分创建路径不落 member 行）。
    """
    row = WorkspaceMember.objects.select_related(None).filter(
        workspace__slug=slug, member=user, is_active=True,
    ).values_list("role", "workspace__owner_id").first()
    if row is None:
        # 无 member 行：仍可能是 owner（创建路径未落行）
        owner_id = Workspace.objects.filter(slug=slug).values_list("owner_id", flat=True).first()
        return WS_ADMIN if owner_id == user.id else None
    role, owner_id = row
    if owner_id == user.id:
        return WS_ADMIN
    return role


def _is_project_member(user, slug, project_id, min_role: int) -> bool:
    """项目成员校验；工作区管理员旁路（对齐 Plane allow_permission 语义）。"""
    ws_role = _workspace_role(user, slug)
    if ws_role is not None and ws_role >= WS_ADMIN:
        return True
    return ProjectMember.objects.filter(
        member=user, project_id=project_id, project__workspace__slug=slug, is_active=True, role__gte=min_role,
    ).exists()


class OrchestrationScopePermission(BasePermission):
    """default-deny 授权：声明检查在 has_permission 里集中完成。

    读方法（GET/HEAD/OPTIONS）用元组第一项（读角色），其余方法用第二项
    （写角色）。未声明任何作用域 → 一律 False（fail-closed）。
    """

    message = "permission scope not declared or insufficient role"

    def has_permission(self, request, view):
        if getattr(view, "authenticated_only", False):
            return request.user and request.user.is_authenticated

        ws_roles = getattr(view, "workspace_roles", None)
        pj_roles = getattr(view, "project_roles", None)
        if not ws_roles and not pj_roles:
            return False  # default-deny：未声明即拒绝

        slug = view.kwargs.get("slug")
        if not slug or not request.user or not request.user.is_authenticated:
            return False

        if ws_roles:
            need = ws_roles[0] if request.method in _SAFE_METHODS else ws_roles[1]
            role = _workspace_role(request.user, slug)
            return role is not None and role >= need

        # project_roles：URL 必含 project_id（路由已保证）
        project_id = view.kwargs.get("project_id")
        if not project_id:
            return False
        need = pj_roles[0] if request.method in _SAFE_METHODS else pj_roles[1]
        return _is_project_member(request.user, slug, project_id, need)


class OrchestrationBaseView(BaseAPIView):
    """编排域用户态端点基类：接入 default-deny 授权。

    子类三选一声明：authenticated_only / workspace_roles / project_roles。
    internal 端点（/internal/**，独立 token 或签名鉴权）不继承本类。
    """

    permission_classes = [OrchestrationScopePermission]
