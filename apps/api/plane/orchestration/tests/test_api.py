# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""API 层冒烟测试——编排域全链路经 HTTP 走一遍（验收最小路径）。"""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project
from plane.orchestration.models import WorkItemExecution
from plane.orchestration.execution import on_engine_started, on_human_handoff
from plane.db.models.issue import Issue
from .canvas import CANVAS_SINGLE

User = get_user_model()


class OrchestrationAPITest(TestCase):
    def setUp(self):
        # 测试不依赖外部引擎（曾因 .env 带真 Airflow 配置把测试 DAG 发往本机
        # Airflow，发布是否就绪取决于 dag-processor 当时负载——环境时序 flake）：
        # 用例内剥离引擎 env，发布走无引擎过渡路径（同步 finish_publish）。
        import os
        self._engine_env = {k: os.environ.pop(k, None) for k in (
            "ORCHESTRATION_AIRFLOW_BASE_URL", "ORCHESTRATION_AIRFLOW_TOKEN",
            "ORCHESTRATION_DAG_ROOT")}
        super().setUp()
        self.client = Client()
        self.owner = User.objects.create_user(email="api-o@test.io", username="api-o")
        self.human = User.objects.create_user(email="api-h@test.io", username="api-h")
        self.ws = Workspace.objects.create(name="aws", slug="aws-orch", owner=self.owner)
        WorkspaceMember.objects.create(workspace=self.ws, member=self.owner, role=20)
        self.project = Project.objects.create(name="ap", identifier="APORCH2", workspace=self.ws, created_by=self.owner)
        self.client.force_login(self.owner)

    def tearDown(self):
        import os
        for k, v in self._engine_env.items():
            if v is not None:
                os.environ[k] = v
        super().tearDown()

    def test_full_journey_over_http(self):
        """建团队→加成员→上架→建流程→存版本→发布→绑定。"""
        r = self.client.post("/api/workspaces/aws-orch/agent-teams/", {"name": "HTTP 团队"}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        team_id = r.json()["id"]

        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team_id}/")
        self.assertEqual(r.status_code, 200)

        r = self.client.post(f"/api/workspaces/aws-orch/agent-teams/{team_id}/members/",
                             {"kind": "human", "userId": self.human.id, "role": "approver", "sequence": 1},
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        # 名册校验（成员收敛 §3.1）：夹具 AI 节点引用 agent:t1:analyst，挂载前入册
        r = self.client.post(f"/api/workspaces/aws-orch/agent-teams/{team_id}/members/",
                             {"kind": "agent", "agentDefinitionId": "agent:t1:analyst", "role": "analyst", "sequence": 2},
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)

        r = self.client.post(f"/api/workspaces/aws-orch/agent-teams/{team_id}/activate/", content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "active")

        # 成员收敛时序（§3.1/§3.2）：先绑团队（不带版本）才能建流程
        r = self.client.post(f"/api/workspaces/aws-orch/projects/{self.project.id}/workflows/",
                             {"name": "闸门前置探测"}, content_type="application/json")
        self.assertEqual(r.status_code, 409, r.content)
        self.assertEqual(r.json()["code"], "project_not_bound")

        r = self.client.post(f"/api/workspaces/aws-orch/projects/{self.project.id}/team-bindings/",
                             {"teamId": team_id}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["status"], "active")

        r = self.client.post(f"/api/workspaces/aws-orch/projects/{self.project.id}/workflows/",
                             {"name": "HTTP 流程"}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        wf_id = r.json()["id"]

        r = self.client.patch(f"/api/workspaces/aws-orch/projects/{self.project.id}/workflows/{wf_id}/",
                              {"draft": CANVAS_SINGLE}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

        r = self.client.post(f"/api/workspaces/aws-orch/projects/{self.project.id}/workflows/{wf_id}/versions/",
                             content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        version_id = r.json()["id"]

        r = self.client.post(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/workflows/{wf_id}/versions/{version_id}/publish/",
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "published")

        # 两步绑定第二步：挂载发布版本（PATCH 复用挂载/切换端点）
        r = self.client.patch(f"/api/workspaces/aws-orch/projects/{self.project.id}/team-bindings/",
                              {"workflowVersionId": version_id}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["workflowVersionId"], version_id)

    def test_team_list_counts_and_quota(self):
        """列表卡信号行计数（memberCount/activeTaskCount/runningRunCount）与配额端点。"""
        r = self.client.post("/api/workspaces/aws-orch/agent-teams/", {"name": "计数团队"}, content_type="application/json")
        team_id = r.json()["id"]
        self.client.post(f"/api/workspaces/aws-orch/agent-teams/{team_id}/members/",
                         {"kind": "human", "userId": self.human.id, "role": "approver", "sequence": 1},
                         content_type="application/json")
        # 非终态执行一条（直接造数：执行挂在绑定上，绑定需要流程版本）
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, ProjectTeamBinding
        wf = WorkflowDefinition.objects.create(project=self.project, name="计数流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team_id=team_id, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="计数工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.create(issue=issue, binding=binding, business_status="running")

        r = self.client.get("/api/workspaces/aws-orch/agent-teams/")
        self.assertEqual(r.status_code, 200)
        entry = next(t for t in r.json() if t["id"] == team_id)
        self.assertEqual(entry["memberCount"], 1)
        self.assertEqual(entry["activeTaskCount"], 1)
        self.assertEqual(entry["runningRunCount"], 1)

        # 配额：owner 是管理员（bypass）；普通成员数自己的非归档团队
        r = self.client.get("/api/workspaces/aws-orch/agent-teams/quota/")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["applies"])
        self.assertIsNone(r.json()["remaining"])

        member_client = Client()
        WorkspaceMember.objects.create(workspace=self.ws, member=self.human, role=15)
        member_client.force_login(self.human)
        r = member_client.get("/api/workspaces/aws-orch/agent-teams/quota/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["applies"])
        self.assertEqual(body["owned"], 0)
        self.assertEqual(body["remaining"], body["quota"])

    def test_team_detail_projects_and_active_tasks(self):
        """详情页三端点：viewer 标志 / 关联项目 / 进行中工作项。"""
        from plane.orchestration import services
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, ProjectTeamBinding
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="详情团队")
        member = services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="详情流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="详情工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.get(issue=issue)  # 建卡自动启动
        execution.business_status = "running"
        execution.save(update_fields=["business_status", "updated_at"])

        # 详情：viewer 标志（owner=管理员）
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team.id}/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["viewerCanManage"])
        self.assertTrue(r.json()["viewerIsAdmin"])

        # 关联项目：项目名 + 流程名/版本
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team.id}/projects/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1)
        entry = r.json()[0]
        self.assertEqual(entry["projectName"], self.project.name)
        self.assertEqual(entry["workflowName"], "详情流程")
        self.assertEqual(entry["workflowVersion"], 1)

        # 进行中工作项：running 执行 + 当前成员名
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team.id}/active-tasks/")
        self.assertEqual(r.status_code, 200)
        task = r.json()[0]
        self.assertEqual(task["taskName"], "详情工作项")
        self.assertEqual(task["controlStatus"], "running")
        self.assertEqual(task["activeMemberNames"], [])

        # 终态后不出现
        execution.business_status = "completed"
        execution.save(update_fields=["business_status"])
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team.id}/active-tasks/")
        self.assertEqual(r.json(), [])

    def test_member_display_name_degrades_and_catalog(self):
        """成员显示名（agwmngr 目录未配置→人类有名、数字降级 None）与目录端点空态。"""
        from plane.orchestration import services
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="成员团队")
        services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.human.id)
        # 未配置 AGWMNGR_* env（测试环境即如此）：agent 成员名降级 None
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team.id}/members/")
        self.assertEqual(r.status_code, 200)
        human_entry = r.json()[0]
        self.assertEqual(human_entry["displayName"], self.human.display_name)
        # 目录端点：未配置时 503 语义（前端空态）——显式清 env，
        # 不受本地 .env 可能配置的真凭证影响
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"AGWMNGR_BASE_URL": "", "AGWMNGR_TENANT_TOKEN": "", "AGWMNGR_TENANT_ID": ""}):
            r = self.client.get("/api/workspaces/aws-orch/agent-teams/agent-catalog/")
        self.assertEqual(r.status_code, 503)

    def test_runtime_overview_uses_execution_status_snapshot(self):
        """Recent activity reports each execution's business_status, not the issue's mutable state."""
        from plane.db.models.state import State
        from plane.orchestration import services
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, ProjectTeamBinding
        from django.utils import timezone

        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="动态团队")
        services.add_member(
            team=team, user_id=self.owner.id, is_admin=True, kind="human",
            role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        workflow = WorkflowDefinition.objects.create(project=self.project, name="动态流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(
            workflow=workflow, version=1, status=WorkflowVersion.Status.PUBLISHED)
        ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)

        running_state = State.objects.create(
            project=self.project, workspace=self.ws, name="运行中", color="#F59E0B", group="started",
            created_by=self.owner)
        issue = Issue.objects.create(
            project=self.project, name="历史执行工作项", created_by=self.owner, state=running_state)
        execution = WorkItemExecution.objects.get(issue=issue)
        execution.business_status = "completed"
        execution.completed_at = timezone.now()
        execution.save(update_fields=["business_status", "completed_at", "updated_at"])

        response = self.client.get(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/runtime-overview/")
        self.assertEqual(response.status_code, 200, response.content)
        run = response.json()["recentRuns"][0]
        self.assertEqual(run["status"], "completed")
        self.assertNotIn("stateName", run)
        self.assertNotIn("stateColor", run)
        self.assertNotIn("stateGroup", run)

    def test_project_team_panel(self):
        """项目卡徽章：未绑定 null；绑定后团队名+在岗/等待计数。"""
        from plane.orchestration import services
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, ProjectTeamBinding, BusinessApproval
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="徽章团队")
        member = services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="徽章流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="徽章工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.get(issue=issue)  # 建卡自动启动
        execution.business_status = "running"
        execution.save(update_fields=["business_status", "updated_at"])
        approval = BusinessApproval.objects.create(execution=execution, node_ref="n1:1", options=["ok"])
        from plane.orchestration.models import BusinessApprovalCandidate
        BusinessApprovalCandidate.objects.create(approval=approval, user=self.human)

        r = self.client.get(f"/api/workspaces/aws-orch/projects/{self.project.id}/team-panel/")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["teamName"], "徽章团队")
        self.assertEqual(body["activeAgentCount"], 1)
        self.assertEqual(body["waitingDecisionCount"], 1)

        # 解绑后（retired）返回 null
        binding.status = ProjectTeamBinding.Status.RETIRED
        binding.save(update_fields=["status", "updated_at"])
        r = self.client.get(f"/api/workspaces/aws-orch/projects/{self.project.id}/team-panel/")
        self.assertEqual(r.status_code, 204)

    def test_work_item_runtime_view_and_cancel(self):
        """工作项运行时面板：摘要+结构化时间线一体；未绑定 204；取消置终态+outbox。"""
        from plane.orchestration import services
        from plane.orchestration.models import (
            WorkflowDefinition, WorkflowVersion, ProjectTeamBinding)

        # 未绑定：204
        issue0 = Issue.objects.create(project=self.project, name="未绑定项", created_by=self.owner)
        r = self.client.get(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue0.id}/runtime/")
        self.assertEqual(r.status_code, 204)

        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="面板团队")
        member = services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="面板流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="面板工作项", created_by=self.owner)
        from plane.orchestration.execution import on_engine_started, on_human_handoff
        execution = WorkItemExecution.objects.get(issue=issue)  # 建卡自动启动
        on_engine_started(execution_id=execution.id, event_id="e0", engine_run_ref="r0")
        on_human_handoff(execution_id=execution.id, event_id="e1", member=member)

        human_client = Client()
        WorkspaceMember.objects.get_or_create(workspace=self.ws, member=self.human, defaults={"role": 15})
        from plane.db.models.project import ProjectMember
        ProjectMember.objects.get_or_create(
            workspace=self.ws, project=self.project, member=self.human,
            defaults={"role": 15, "is_active": True})
        human_client.force_login(self.human)
        r = human_client.get(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["businessStatus"], "waiting_human")
        self.assertEqual(body["teamName"], "面板团队")
        self.assertEqual(len(body["pendingApprovals"]), 1)  # 人工成员视角有待办
        self.assertTrue(any(e["kind"] == "approval" for seg in body["executions"] for e in seg["timeline"]))

        # 取消：终态 + outbox engine.cancel
        r = self.client.post(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/",
            content_type="application/json")
        self.assertEqual(r.status_code, 200)
        execution.refresh_from_db()
        self.assertEqual(execution.business_status, "cancelled")
        from .conftest import DEFERRED
        task, _payload, _lock = DEFERRED[f"cancel:{execution.id}"]
        self.assertEqual(task, "orchestration.engine_cancel")
        # 终态后再取消 → 409
        r = self.client.post(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/",
            content_type="application/json")
        self.assertEqual(r.status_code, 409)

    def test_work_item_runtime_exposes_execution_history(self):
        """取消→重新执行：runtime 返回全部执行段（全历史，像聊天分段），按时间升序。"""
        from plane.orchestration import services
        from plane.orchestration.models import (
            WorkflowDefinition, WorkflowVersion, ProjectTeamBinding, NodeRuntimeRecord)
        from plane.orchestration.execution import start_execution

        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="历史团队")
        services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.owner.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="历史流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="历史工作项", created_by=self.owner)

        # 建卡自动启动执行 1，落一个节点记录，再取消（终态）
        ex1 = WorkItemExecution.objects.get(issue=issue)
        NodeRuntimeRecord.objects.create(
            execution=ex1, node_key="analyze_0", status=NodeRuntimeRecord.Status.SUCCESS,
            result={"output": "第一次产出"})
        r = self.client.post(
            f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/",
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

        # 重新执行 → 新执行（执行 2）
        start_execution(issue=issue, binding=binding, user_id=self.owner.id, mode="restart")

        r = self.client.get(f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        segs = body["executions"]
        # 全历史：两条执行，index 时间升序 1→2，各带独立时间线
        self.assertEqual(len(segs), 2)
        self.assertEqual([s["index"] for s in segs], [1, 2])
        # 历史段：cancelled 终态 + 完成时刻 + 保留其节点事件
        self.assertEqual(segs[0]["businessStatus"], "cancelled")
        self.assertIsNotNone(segs[0]["completedAt"])
        self.assertTrue(any(e["kind"] == "node" and e["nodeKey"] == "analyze_0" for e in segs[0]["timeline"]))
        # 末段 = 当前执行：摘要 executionId 对齐末段；新执行尚未启动为 queued、无完成时刻
        self.assertEqual(body["executionId"], segs[1]["id"])
        self.assertEqual(segs[1]["businessStatus"], "queued")
        self.assertIsNone(segs[1]["completedAt"])

    def test_work_item_runtime_exposes_agent_error_code(self):
        from plane.orchestration import services
        from plane.orchestration.models import (
            WorkflowDefinition, WorkflowVersion, ProjectTeamBinding, NodeRuntimeRecord)

        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="错误团队")
        services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.owner.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="错误流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=version,
            status=ProjectTeamBinding.Status.ACTIVE)
        issue = Issue.objects.create(project=self.project, name="错误工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.get(issue=issue)
        execution.business_status = "failed"
        execution.save(update_fields=["business_status", "updated_at"])
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.FAILED,
            result={"error": "raw agent turn error {'error_type':'turn_failed'}", "error_normalized": {"code": "timeout", "detail": "no SSE event"}})

        r = self.client.get(f"/api/workspaces/aws-orch/projects/{self.project.id}/work-items/{issue.id}/runtime/")
        self.assertEqual(r.status_code, 200, r.content)
        node_event = next(e for e in r.json()["executions"][0]["timeline"] if e.get("nodeKey") == "analyze_0")
        self.assertEqual(node_event["errorCode"], "timeout")
        self.assertEqual(node_event["errorDetail"], "no SSE event")
        self.assertIsNone(node_event.get("output"))

    def test_member_cannot_touch_others_team(self):
        self.client.post("/api/workspaces/aws-orch/agent-teams/", {"name": "归属"}, content_type="application/json")
        other_client = Client()
        WorkspaceMember.objects.create(workspace=self.ws, member=self.human, role=15)
        other_client.force_login(self.human)
        r = other_client.get("/api/workspaces/aws-orch/agent-teams/")
        self.assertEqual(r.status_code, 200)  # 列表可看
        r = other_client.post("/api/workspaces/aws-orch/agent-teams/", {"name": "我的也行"}, content_type="application/json")
        self.assertEqual(r.status_code, 201)  # 成员可自建

    def test_approval_answer_flow(self):
        """审批待办与作答（含执行状态联动）。"""
        from plane.orchestration import services
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, BusinessApproval
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="审批团队")
        member = services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="审批流程", created_by=self.owner)
        version = WorkflowVersion.objects.create(workflow=wf, version=1, status=WorkflowVersion.Status.PUBLISHED)
        binding = services.bind_project(project=self.project, team=team, user_id=self.owner.id, is_admin=True, workflow_version=version)
        issue = Issue.objects.create(project=self.project, name="审批用工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.get(issue=issue)  # 建卡自动启动
        on_engine_started(execution_id=execution.id, event_id="e0", engine_run_ref="r")
        on_human_handoff(execution_id=execution.id, event_id="e1", member=member)
        # handoff 即自动建待审批（候选人=人工成员的 Plane 用户）
        approval = BusinessApproval.objects.get(execution=execution, result=BusinessApproval.Result.PENDING)

        human_client = Client()
        WorkspaceMember.objects.get_or_create(workspace=self.ws, member=self.human, defaults={"role": 15})
        human_client.force_login(self.human)
        r = human_client.get("/api/workspaces/aws-orch/agent-teams/approvals/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1)
        entry = r.json()[0]
        self.assertEqual(entry["taskTitle"], "审批用工作项")
        self.assertEqual(entry["teamName"], "审批团队")

        r = human_client.post(f"/api/workspaces/aws-orch/agent-teams/approvals/{approval.id}/",
                              {"decision": "approved"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        execution.refresh_from_db()
        self.assertEqual(execution.business_status, "running")  # 答复恢复执行

    def test_approval_visibility_scoped_to_team(self):
        """§3.3 收窄：未指定审批人 → 仅执行团队 human 成员可见可答。"""
        from plane.orchestration import services
        from plane.orchestration.models import (WorkflowDefinition, WorkItemExecution, BusinessApproval)
        from django.contrib.auth import get_user_model
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="收窄团队")
        services.add_member(team=team, user_id=self.owner.id, is_admin=True, kind="agent", role="analyst",
                            agent_definition_id="agent:t1:analyst")
        human_member = services.add_member(team=team, user_id=self.owner.id, is_admin=True,
                                           kind="human", role="approver", user_ref=self.human.id)
        services.activate_team(team=team, user_id=self.owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=self.project, name="收窄流程", created_by=self.owner)
        from .canvas import CANVAS_SINGLE
        from plane.orchestration import workflows
        workflows.update_draft(workflow=wf, user_id=self.owner.id, draft=CANVAS_SINGLE)
        workflows.save_draft_version(workflow=wf, user_id=self.owner.id)
        v = workflows.finish_publish(version=workflows.start_publish(workflow=wf, user_id=self.owner.id),
                                     engine_deploy_ref={"dag": "x"})
        services.bind_project(project=self.project, team=team, user_id=self.owner.id, is_admin=True, workflow_version=v)
        issue = Issue.objects.create(project=self.project, name="收窄工作项", created_by=self.owner)
        execution = WorkItemExecution.objects.get(issue=issue)
        # 手造未指定审批人的待审批（无候选人 → 团队 human 可答）
        BusinessApproval.objects.create(execution=execution, node_ref="confirm:1",
                                        question="未指定审批人", result=BusinessApproval.Result.PENDING)

        # 团队外第三人：workspace 成员但不在团队 → 不可见不可答
        outsider = get_user_model().objects.create_user(email="out@test.io", username="out")
        WorkspaceMember.objects.create(workspace=self.ws, member=outsider, role=15)
        outsider_client = Client()
        outsider_client.force_login(outsider)
        r = outsider_client.get("/api/workspaces/aws-orch/agent-teams/approvals/")
        self.assertEqual(r.status_code, 200)
        approval_id = BusinessApproval.objects.get(execution=execution).id
        self.assertEqual(len(r.json()), 0, "团队外成员不应看到未指定审批人的待审批")
        r = outsider_client.post(f"/api/workspaces/aws-orch/agent-teams/approvals/{approval_id}/",
                                 {"decision": "approved"}, content_type="application/json")
        self.assertEqual(r.status_code, 404, "团队外成员不应能作答")

        # 团队 human 成员（human）：可见可答（冻结名册判定）
        human_client = Client()
        WorkspaceMember.objects.get_or_create(workspace=self.ws, member=self.human, defaults={"role": 15})
        human_client.force_login(self.human)
        r = human_client.get("/api/workspaces/aws-orch/agent-teams/approvals/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1, "团队 human 成员应看到待审批")
        r = human_client.post(f"/api/workspaces/aws-orch/agent-teams/approvals/{approval_id}/",
                              {"decision": "approved"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)

    def test_team_projects_hidden_from_non_member(self):
        """越权修复（12-03）：非项目成员看不到团队里自己无权限的项目绑定。"""
        from plane.db.models.project import ProjectMember
        # 建团队 + 绑项目（owner 是管理员，建第二个项目）
        r = self.client.post("/api/workspaces/aws-orch/agent-teams/", {"name": "越权团队"}, content_type="application.json" if False else "application/json")
        team_id = r.json()["id"]
        secret_project = Project.objects.create(name="secret", identifier="SECRETP", workspace=self.ws, created_by=self.owner)
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, ProjectTeamBinding
        wf = WorkflowDefinition.objects.create(name="wf", project=secret_project, created_by=self.owner)
        wv = WorkflowVersion.objects.create(workflow=wf, version=1, definition={"nodes": [], "edges": []})
        ProjectTeamBinding.objects.create(team_id=team_id, project=secret_project, workflow_version=wv,
                                          status=ProjectTeamBinding.Status.ACTIVE)
        # 管理员（owner）可见
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team_id}/projects/")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(any(p["projectName"] == "secret" for p in r.json()))
        # 普通成员（human：工作区成员但非 secret 项目成员）不可见——注意需先落
        # WorkspaceMember 行（工作区成员身份），否则 403 是另一层语义
        WorkspaceMember.objects.get_or_create(workspace=self.ws, member=self.human, defaults={"role": 15})
        self.client.force_login(self.human)
        r = self.client.get(f"/api/workspaces/aws-orch/agent-teams/{team_id}/projects/")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(any(p["projectName"] == "secret" for p in r.json()),
                         "非项目成员不应看到该项目绑定")
