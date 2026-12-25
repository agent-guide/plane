# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""剪枝闸门测试：条件分支已选后，死分支节点的 start/observe 权威判 skipped。

竞态场景（2026-11-03 物流演示实测）：传感器先于 worker 的 PENDING→SKIPPED
剪枝把死分支人工节点拉起（running + 已建审批）——闸门需在 start/observe
复核可达性并作废审批，否则 join 依赖死锁。
"""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project
from plane.db.models.issue import Issue
from plane.orchestration import services, workflows
from plane.orchestration.models import (
    BusinessApproval, NodeRuntimeRecord, WorkflowDefinition,
)
from plane.orchestration.execution import start_execution

User = get_user_model()

# 条件 + 双分支：check 完整→declare；缺失→fill(人工)→declare
# 数字员工节点后的分派必须指定系统判断失败时来选的人（设计 §四）。
DISPATCH = {"mode": "single", "expertId": "agent:t1:analyst"}


def canvas_with_approver(approver_id: str) -> dict:
    import copy
    canvas = copy.deepcopy(CANVAS_CONDITION)
    for edge in canvas["edges"]:
        if "dispatch" in edge:
            edge["dispatch"]["approverUserIds"] = [approver_id]
    return canvas
CANVAS_CONDITION = {
    "version": 1,
    "nodes": [
        {"id": "check", "type": "agent", "position": {"x": 100, "y": 200},
         "data": {"name": "check", "expertId": "agent:t1:analyst", "prompt": "judge"}},
        {"id": "fill", "type": "human_confirm", "position": {"x": 320, "y": 400},
         "data": {"name": "fill", "approverUserId": "", "prompt": "fill missing"}},
        {"id": "declare", "type": "agent", "position": {"x": 560, "y": 200},
         "data": {"name": "declare", "prompt": "declare", "expertId": "agent:t1:analyst"}},
    ],
    "edges": [
        {"source": "check", "target": "declare", "label": "ok", "dispatch": {**DISPATCH}},
        {"source": "check", "target": "fill", "label": "missing", "dispatch": {**DISPATCH}},
        {"source": "fill", "target": "declare"},
    ],
}


class PruneGateTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="pg-o@test.io", username="pg-o")
        cls.ws = Workspace.objects.create(name="pgws", slug="pgws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        cls.project = Project.objects.create(name="pgp", identifier="PGORCH", workspace=cls.ws, created_by=cls.owner)
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.owner.id, is_admin=True, name="pg团队")
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="human", role="dev", user_ref=cls.owner.id)
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent", role="analyst", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)
        cls.workflow = WorkflowDefinition.objects.create(project=cls.project, name="pg流程", created_by=cls.owner)
        workflows.update_draft(workflow=cls.workflow, user_id=cls.owner.id, draft=canvas_with_approver(str(cls.owner.id)))
        v = workflows.save_draft_version(workflow=cls.workflow, user_id=cls.owner.id)
        publishing = workflows.start_publish(workflow=cls.workflow, user_id=cls.owner.id)
        cls.version = workflows.finish_publish(version=publishing, engine_deploy_ref={"dag": "x"})
        cls.fill_key = next(n["key"] for n in cls.version.definition["nodes"] if n.get("name") == "fill")
        cls.declare_key = next(n["key"] for n in cls.version.definition["nodes"] if n.get("name") == "declare")
        cls.issue = Issue.objects.create(project=cls.project, name="pg工作项", created_by=cls.owner)
        cls.binding = services.bind_project(
            project=cls.project, team=cls.team, user_id=cls.owner.id, is_admin=True, workflow_version=cls.version)

    def setUp(self):
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "pg-token"
        self.client = Client()
        self.ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.ex.engine_run_ref = "pg-run-1"
        self.ex.save(update_fields=["engine_run_ref"])
        # 前置：check 节点已成功并选择 ok 分支
        check_key = next(n["key"] for n in self.version.definition["nodes"] if n.get("name") == "check")
        self.check = NodeRuntimeRecord.objects.create(
            execution=self.ex, node_key=check_key, status=NodeRuntimeRecord.Status.SUCCESS,
            result={"dispatch": {"chosenBranches": ["ok"]}})
        # 竞态残留：fill 节点已被传感器拉起（running）且建了待审批
        self.fill = NodeRuntimeRecord.objects.create(
            execution=self.ex, node_key=self.fill_key, status=NodeRuntimeRecord.Status.RUNNING)
        self.approval = BusinessApproval.objects.create(
            execution=self.ex, node_ref=self.fill_key, question="fill missing")

    def _url(self, node_key, action=""):
        base = f"/api/internal/workflow-runs/pg-run-1/nodes/{node_key}/"
        return f"{base}{action}/" if action else base

    def test_observe_prunes_running_dead_branch_and_voids_approval(self):
        r = self.client.get(self._url(self.fill_key), HTTP_X_ORCHESTRATION_TOKEN="pg-token")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "skipped")
        self.fill.refresh_from_db()
        self.assertEqual(self.fill.status, NodeRuntimeRecord.Status.SKIPPED)
        self.approval.refresh_from_db()
        self.assertEqual(self.approval.result, BusinessApproval.Result.SUPERSEDED)

    def test_start_gate_blocks_dead_branch_before_handoff(self):
        NodeRuntimeRecord.objects.filter(pk=self.fill.pk).update(status=NodeRuntimeRecord.Status.PENDING)
        r = self.client.post(self._url(self.fill_key, "start"),
                             {"eventId": "e1", "payload": {"nodeKey": self.fill_key}},
                             content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="pg-token")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "skipped")
        self.fill.refresh_from_db()
        self.assertEqual(self.fill.status, NodeRuntimeRecord.Status.SKIPPED)
        # start 被闸门拦截：不产生 agent.invoke 命令
        from .conftest import DEFERRED
        self.assertFalse(any(
            task == "orchestration.agent_invoke" and payload.get("nodeKey") == self.fill_key
            for _key, (task, payload, _lock) in DEFERRED.items()))

    def test_live_branch_untouched(self):
        r = self.client.post(self._url(self.declare_key, "start"),
                             {"eventId": "e2", "payload": {"nodeKey": self.declare_key}},
                             content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="pg-token")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "running")
