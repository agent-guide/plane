# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""授权角色矩阵（端到端真实 HTTP，2026-12-03 批 1）。

每类端点 × 每种角色用 Client 真实请求断言状态码——不是单点用例的堆砌，
是「哪类人能干哪类事」的全貌契约。新增端点类别时应在此补一行矩阵。

角色夹具：stranger（非工作区）/ guest(5) / member(15) / admin(20, owner)；
项目维度：project_member（member 在项目内）/ 非项目成员的工作区成员。
"""

from django.test import TestCase, Client

from django.contrib.auth import get_user_model
from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project, ProjectMember
from plane.orchestration import services

User = get_user_model()


class PermissionMatrixTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_user(email="mx-a@t.io", username="mx-a")
        cls.member = User.objects.create_user(email="mx-m@t.io", username="mx-m")
        cls.guest = User.objects.create_user(email="mx-g@t.io", username="mx-g")
        cls.stranger = User.objects.create_user(email="mx-s@t.io", username="mx-s")
        cls.ws = Workspace.objects.create(name="mxws", slug="mxws-orch", owner=cls.admin)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.admin, role=20)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.member, role=15)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.guest, role=5)
        # stranger 不落 member 行
        cls.project = Project.objects.create(name="mxp", identifier="MXP", workspace=cls.ws)
        ProjectMember.objects.create(workspace=cls.ws, project=cls.project,
                                     member=cls.member, role=15, is_active=True)
        # 团队（部分端点依赖）
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.admin.id, is_admin=True, name="矩阵团队")
        services.add_member(team=cls.team, user_id=cls.admin.id, is_admin=True, kind="human",
                            role="dev", user_ref=cls.admin.id)
        services.activate_team(team=cls.team, user_id=cls.admin.id, is_admin=True)

    def _c(self, user) -> Client:
        c = Client()
        c.force_login(user)
        return c

    # ── 工作区读（成员门）──────────────────────────────────────────
    def test_workspace_read_matrix(self):
        url = "/api/workspaces/mxws-orch/agent-teams/"
        self.assertEqual(self._c(self.admin).get(url).status_code, 200)
        self.assertEqual(self._c(self.member).get(url).status_code, 200)
        self.assertEqual(self._c(self.guest).get(url).status_code, 403, "访客不可读团队目录")
        self.assertEqual(self._c(self.stranger).get(url).status_code, 403, "陌生人拒绝")

    # ── 工作区写（成员门：成员可自建团队）────────────────────────
    def test_workspace_write_create_team(self):
        url = "/api/workspaces/mxws-orch/agent-teams/"
        r = self._c(self.member).post(url, {"name": "成员建的"}, content_type="application/json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(
            self._c(self.guest).post(url, {"name": "x"}, content_type="application/json").status_code,
            403, "访客不可建团队")

    # ── 管理员写（团队生命周期）──────────────────────────────────
    def test_admin_write_lifecycle(self):
        url = f"/api/workspaces/mxws-orch/agent-teams/{self.team.id}/archive/"
        self.assertEqual(
            self._c(self.member).post(url, {}, content_type="application/json").status_code,
            403, "普通成员不可归档团队")
        r = self._c(self.admin).post(url, {}, content_type="application/json")
        self.assertIn(r.status_code, (200, 400, 409), "管理员放行（业务码不限）")

    # ── 连接器（工作区凭据：仅管理员）────────────────────────────
    def test_connections_admin_only(self):
        url = "/api/workspaces/mxws-orch/connections/"
        self.assertEqual(self._c(self.admin).get(url).status_code, 200)
        self.assertEqual(self._c(self.member).get(url).status_code, 403, "连接器含凭据，成员禁入")

    # ── 项目读（项目成员门；工作区管理员旁路）────────────────────
    def test_project_read_matrix(self):
        url = f"/api/workspaces/mxws-orch/projects/{self.project.id}/workflows/"
        self.assertEqual(self._c(self.member).get(url).status_code, 200, "项目成员可读")
        self.assertEqual(self._c(self.admin).get(url).status_code, 200, "工作区管理员旁路")
        # 工作区成员但非本项目成员 → 拒绝（核心越权修复语义）
        outsider = User.objects.create_user(email="mx-o@t.io", username="mx-o")
        WorkspaceMember.objects.create(workspace=self.ws, member=outsider, role=15)
        self.assertEqual(self._c(outsider).get(url).status_code, 403, "非项目成员禁读")

    # ── 项目写（执行触发：项目成员门）────────────────────────────
    def test_project_write_start_execution(self):
        url = f"/api/workspaces/mxws-orch/projects/{self.project.id}/executions/start/"
        outsider = User.objects.create_user(email="mx-o2@t.io", username="mx-o2")
        WorkspaceMember.objects.create(workspace=self.ws, member=outsider, role=15)
        self.assertEqual(
            self._c(outsider).post(url, {}, content_type="application/json").status_code,
            403, "非项目成员不可触发执行")
        r = self._c(self.member).post(url, {}, content_type="application/json")
        self.assertIn(r.status_code, (400, 404, 409), "项目成员放行到业务校验（码不限）")

    # ── 会话（工作区成员门）──────────────────────────────────────
    def test_conversation_matrix(self):
        url = "/api/workspaces/mxws-orch/agent-teams/conversations/"
        self.assertEqual(self._c(self.member).get(url).status_code, 200)
        self.assertEqual(self._c(self.stranger).get(url).status_code, 403)

    # ── 租户绑定（工作区成员门；12-04 定案后清单端点已随 env 机制退役）──
    def test_workspace_binding_requires_membership(self):
        url = "/api/workspaces/mxws-orch/orchestration/binding/"
        self.assertEqual(self._c(self.stranger).get(url).status_code, 403, "非工作区成员拒绝")
        self.assertIn(Client().get(url).status_code, (401, 403), "未登录拒绝（401 认证层/403 授权层）")
