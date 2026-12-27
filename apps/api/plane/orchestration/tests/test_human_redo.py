# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""人工确认「驳回=重做」语义测试（v2 定案 2026-11-15）：
- 默认形态驳回 → 上游最近 AI 节点重派（humanAnswer 注入 + attempt 自增 +
  确认节点回 PENDING），不取消执行
- 画布自定义选项驳回 → 维持终止语义（取消执行）
- 通过 → 拍板备注/附件落节点 output（下游 prior_outputs 携带）+ 评论回写
- start 人工分支：上游在跑时不重建审批（防旧产出早建单）
"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project, ProjectMember
from plane.db.models.issue import Issue, IssueComment
from plane.orchestration import services, workflows
from plane.orchestration.models import (
    BusinessApproval, NodeRuntimeRecord, WorkflowDefinition,
)
from plane.orchestration.execution import start_execution, on_human_handoff

User = get_user_model()

# AI → 人工确认 两节点图（画布形态：type agent/human → 编译后 ai/human_approval）
CANVAS_CONFIRM = {
    "version": 1,
    "nodes": [
        {"id": "analyze", "type": "agent",
         "data": {"name": "analyze", "prompt": "do analysis", "expertId": "agent:t1:analyst"}},
        {"id": "confirm", "type": "human_confirm", "data": {"name": "confirm"}},
    ],
    "edges": [{"source": "analyze", "target": "confirm"}],
}


class HumanRedoTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="hr-o@test.io", username="hr-o")
        cls.ws = Workspace.objects.create(name="hrws", slug="hrws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        cls.project = Project.objects.create(name="hrp", identifier="HRORCH", workspace=cls.ws, created_by=cls.owner)
        ProjectMember.objects.create(workspace=cls.ws, project=cls.project, member=cls.owner, role=20, is_active=True)
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.owner.id, is_admin=True, name="重做团队")
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="human", role="dev", user_ref=cls.owner.id)
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent", role="analyst", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)
        cls.workflow = WorkflowDefinition.objects.create(project=cls.project, name="重做流程", created_by=cls.owner)
        workflows.update_draft(workflow=cls.workflow, user_id=cls.owner.id, draft=CANVAS_CONFIRM)
        v = workflows.save_draft_version(workflow=cls.workflow, user_id=cls.owner.id)
        cls.version = workflows.finish_publish(
            version=workflows.start_publish(workflow=cls.workflow, user_id=cls.owner.id),
            engine_deploy_ref={"dag": "x"})
        cls.issue = Issue.objects.create(project=cls.project, name="重做工作项", created_by=cls.owner)
        cls.binding = services.bind_project(
            project=cls.project, team=cls.team, user_id=cls.owner.id, is_admin=True, workflow_version=cls.version)

    def setUp(self):
        # SQL_ASCII 测试库：中文进 JSON 会炸——默认选项标签与重做前缀全程
        # patch 为 ASCII（作答/重做发生在测试方法体内，不能只包建单阶段）
        from unittest.mock import patch
        from plane.orchestration import execution as execution_mod
        p1 = patch.object(execution_mod, "DEFAULT_HUMAN_OPTIONS",
                          [{"label": "Approve", "value": "approve", "terminal": False},
                           {"label": "Reject", "value": "reject", "terminal": True}])
        p2 = patch.object(execution_mod, "REDO_FEEDBACK_PREFIX", "[REDO]")
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)

    def _waiting_confirm(self, *, custom_options=False):
        """构造：analyze 成功 + confirm 等待人工（含待审批）。"""
        return self._waiting_confirm_inner(custom_options=custom_options)

    def _waiting_confirm_inner(self, *, custom_options=False):
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0",
            status=NodeRuntimeRecord.Status.SUCCESS, attempt=1,
            result={"output": "draft v1"})
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="confirm_1",
            status=NodeRuntimeRecord.Status.RUNNING, attempt=1)
        ex.business_status = "waiting_human"
        ex.save(update_fields=["business_status"])
        on_human_handoff(execution_id=ex.id, event_id="handoff:t1", member=None, node_ref="confirm_1")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="confirm_1", result=BusinessApproval.Result.PENDING)
        if custom_options:
            # 画布自定义选项（终止语义）：落在流程定义节点上（作答端点按定义判定制）
            import json as _json
            from plane.orchestration.models import WorkflowVersion
            d = _json.loads(_json.dumps(self.version.definition))
            for n in d["nodes"]:
                if n["key"] == "confirm_1":
                    n["options"] = [{"label": "Stop", "value": "stop", "terminal": True}]
            WorkflowVersion.objects.filter(id=self.version.id).update(definition=d)
            self.version.refresh_from_db()
            approval.options = [{"label": "Stop", "value": "stop", "terminal": True}]
            approval.save(update_fields=["options"])
        return ex, approval

    def _answer(self, approval, decision, reason="", attachment_ids=None):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        return client.post(
            f"/api/workspaces/hrws-orch/agent-teams/approvals/{approval.id}/",
            {"decision": decision, "reason": reason, "attachment_ids": attachment_ids or []},
            content_type="application/json")
    def _finish_rerun(self, ex):
        from unittest.mock import Mock, patch
        from plane.orchestration.reruns import handle_rerun
        operation = ex.reruns.order_by("-created_at").first()
        self.assertIsNotNone(operation)
        client = Mock()
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=client):
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)
        return operation, client

    def _start_node(self, ex, node_key):
        import os
        from django.test import Client
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "redo-token"
        if not ex.engine_run_ref:
            ex.engine_run_ref = str(ex.id)
            ex.save(update_fields=["engine_run_ref"])
        client = Client()
        response = client.post(
            f"/api/internal/workflow-runs/{ex.engine_run_ref or ex.id}/nodes/{node_key}/start/",
            {"eventId": f"start:{node_key}:redo"}, content_type="application/json",
            HTTP_X_ORCHESTRATION_TOKEN="redo-token")
        self.assertEqual(response.status_code, 200, response.content)
        return response

class HumanRedoTests(HumanRedoTestBase):
    def test_redo_preview_is_read_only_and_lists_affected_steps(self):
        ex, approval = self._waiting_confirm()
        from django.test import Client
        client = Client(); client.force_login(self.owner)
        response = client.post(
            f"/api/workspaces/hrws-orch/agent-teams/approvals/{approval.id}/",
            {"decision": "rejected", "reason": "金额错误", "redoAction": "redo_content", "previewRedo": True},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200, response.content)
        body = response.json()
        self.assertEqual(body["target"]["key"], "analyze_0")
        self.assertEqual([step["key"] for step in body["affectedSteps"]], ["analyze_0", "confirm_1"])
        approval.refresh_from_db(); ex.refresh_from_db()
        self.assertEqual(approval.result, "pending")
        self.assertFalse(ex.reruns.exists())
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0").status, "success")

    def test_reject_requires_a_note_or_an_attachment(self):
        ex, approval = self._waiting_confirm()
        r = self._answer(approval, "rejected")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["code"], "approval_content_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "waiting_human")

    def test_reject_accepts_an_attachment_without_a_note(self):
        from unittest.mock import patch
        ex, approval = self._waiting_confirm()
        # 已挂载到确认单的附件已通过上传链校验，不依赖请求里再伪造一个 ID。
        approval.attachment_ids = ["00000000-0000-0000-0000-000000000001"]
        approval.save(update_fields=["attachment_ids"])
        with patch("plane.orchestration.views.answer_attachment_results", return_value=([], [])):
            r = self._answer(approval, "rejected")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.REJECTED)
        self.assertEqual(approval.reason, "")

    def test_reject_rejects_an_unmounted_fake_attachment_id(self):
        ex, approval = self._waiting_confirm()
        r = self._answer(
            approval, "rejected", attachment_ids=["00000000-0000-0000-0000-000000000001"])
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["code"], "approval_content_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "waiting_human")

    def test_reject_with_an_invalid_target_never_cancels_execution(self):
        ex, approval = self._waiting_confirm()
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        response = client.post(
            f"/api/workspaces/hrws-orch/agent-teams/approvals/{approval.id}/",
            {"decision": "rejected", "reason": "redo", "targetNodeRef": "missing_99"},
            content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "redo_target_required")
        self.assertEqual([item["key"] for item in response.json()["candidates"]], ["analyze_0"])
        approval.refresh_from_db()
        ex.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(ex.business_status, "waiting_human")
        self.assertFalse(ex.reruns.exists())

    def test_reject_redoes_upstream_and_requeues_confirm(self):
        ex, approval = self._waiting_confirm()
        r = self._answer(approval, "rejected", "gross weight should be 480")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")  # 未取消
        upstream = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(upstream.status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(upstream.attempt, 2)
        self.assertEqual(upstream.failure_retries, 0)
        self.assertIn("480", upstream.human_answer)
        # 12-07 消息流：驳回重跑快照了第 1 轮（reason=redo_reject、trigger=驳回意见）
        self.assertEqual(len(upstream.attempts), 1)
        self.assertEqual(upstream.attempts[0]["attempt"], 1)
        self.assertEqual(upstream.attempts[0]["reason"], "redo_reject")
        self.assertIn("480", upstream.attempts[0]["trigger"])
        confirm = NodeRuntimeRecord.objects.get(execution=ex, node_key="confirm_1")
        self.assertEqual(confirm.status, NodeRuntimeRecord.Status.PENDING)
        from .conftest import DEFERRED
        operation, engine = self._finish_rerun(ex)
        engine.rerun_subgraph.assert_called_once()
        self.assertEqual(set(engine.rerun_subgraph.call_args.kwargs["task_ids"]),
                         {"analyze_0", "confirm_1"})
        self._start_node(ex, "analyze_0")
        upstream.refresh_from_db()
        self.assertEqual(upstream.status, NodeRuntimeRecord.Status.RUNNING)
        entry = DEFERRED.get(f"agent_call:{ex.id}:analyze_0:2")
        self.assertIsNotNone(entry)
        self.assertEqual(entry[0], "orchestration.agent_invoke")
        # 驳回去向随确认单落下（过程流里由本人这条说全），不再另发机器人回执
        approval.refresh_from_db()
        self.assertEqual(approval.reason, "gross weight should be 480")
        self.assertEqual(approval.return_target, {"key": "analyze_0", "name": "analyze", "action": "redo"})
        self.assertFalse(IssueComment.objects.filter(
            issue=ex.issue, comment_stripped__contains="重新处理").exists())

    def test_reject_persists_round_started_at(self):
        """12-08 因果排序回归：驳回重做（redo_reject）重置 round_started_at 必须
        落库——旧 save(update_fields=...) 漏了该字段，重跑轮 startedAt 停在上一轮
        开始时刻，前端把「补充后重做」排到「驳回」之前。此处断言驳回后上游 AI
        节点的 round_started_at 从旧值推进到新时刻。"""
        from datetime import timedelta
        from django.utils import timezone as dj_tz
        ex, approval = self._waiting_confirm()
        old_start = dj_tz.now() - timedelta(hours=1)
        NodeRuntimeRecord.objects.filter(execution=ex, node_key="analyze_0").update(
            round_started_at=old_start)
        r = self._answer(approval, "rejected", "gross weight should be 480")
        self.assertEqual(r.status_code, 200, r.content)
        upstream = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        # clear 前只允许排队；ready 并实际 start 后才记录本轮开始时刻。
        self.assertIsNone(upstream.round_started_at)
        self._finish_rerun(ex)
        self._start_node(ex, "analyze_0")
        upstream.refresh_from_db()
        self.assertIsNone(upstream.round_started_at)  # sensor start 仅入队
        from unittest.mock import patch
        from plane.orchestration.worker import handle_agent_invoke
        with patch("plane.orchestration.worker.invoke_agent_node", side_effect=RuntimeError("stop after start")):
            with self.assertRaises(RuntimeError):
                handle_agent_invoke(execution_id=ex.id, node_key="analyze_0", attempt=2)
        upstream.refresh_from_db()
        self.assertIsNotNone(upstream.round_started_at)
        self.assertGreater(upstream.round_started_at, old_start)

    def test_reject_custom_options_still_terminates(self):
        ex, approval = self._waiting_confirm(custom_options=True)
        r = self._answer(approval, "rejected", "stop it")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        approval.refresh_from_db()
        self.assertEqual(ex.business_status, "cancelled")
        self.assertEqual(approval.reason, "stop it")
        node = NodeRuntimeRecord.objects.get(execution=ex, node_key="confirm_1")
        self.assertEqual(node.status, NodeRuntimeRecord.Status.CANCELLED)
        """纯人工流程驳回（无上游 AI 可重做）：终止为 cancelled，不卡在
        waiting_human（12-06 回归实测：redo_no_upstream 被静默吞掉）。"""
        from plane.orchestration import workflows as _wf
        from plane.orchestration.models import NodeRuntimeRecord as NRR
        from plane.orchestration.models import WorkflowDefinition as WD
        # 每项目仅一条活跃绑定：纯人工流程用独立项目
        solo_project = Project.objects.create(
            name="pure-human-p", identifier="HRPURE", workspace=self.ws, created_by=self.owner)
        ProjectMember.objects.create(
            workspace=self.ws, project=solo_project, member=self.owner, role=20, is_active=True)
        solo = {"version": 1, "nodes": [
            {"id": "confirm", "type": "human_confirm", "data": {"name": "confirm"}},
        ], "edges": []}
        wf_solo = WD.objects.create(project=solo_project, name="pure-human", created_by=self.owner)
        _wf.update_draft(workflow=wf_solo, user_id=self.owner.id, draft=solo)
        _wf.save_draft_version(workflow=wf_solo, user_id=self.owner.id)
        v_solo = _wf.finish_publish(
            version=_wf.start_publish(workflow=wf_solo, user_id=self.owner.id),
            engine_deploy_ref={"dag": "y"})
        # 先建卡再绑定：绑定后建卡会触发自动启动，与受控启动冲突
        issue = Issue.objects.create(project=solo_project, name="pure card", created_by=self.owner)
        binding = services.bind_project(
            project=solo_project, team=self.team, user_id=self.owner.id, is_admin=True,
            workflow_version=v_solo)
        ex = start_execution(issue=issue, binding=binding, user_id=self.owner.id)
        NRR.objects.create(execution=ex, node_key="confirm_0",
                           status=NRR.Status.RUNNING, attempt=1)
        ex.business_status = "waiting_human"
        ex.save(update_fields=["business_status"])
        on_human_handoff(execution_id=ex.id, event_id="handoff:solo",
                         member=None, node_ref="confirm_0")
        approval = BusinessApproval.objects.get(
            execution=ex, node_ref="confirm_0", result=BusinessApproval.Result.PENDING)
        r = self._answer(approval, "rejected", "no good")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json().get("terminal"), "cancelled")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "cancelled")

    def test_reject_returns_to_upstream_human_node(self):
        """驳回退回上游人工节点（12-06 定案）：上游人工重开待审批、当前节点回
        PENDING、执行保持 waiting_human，退回理由进上游审批提问。"""
        from plane.orchestration import workflows as _wf
        from plane.orchestration.models import NodeRuntimeRecord as NRR
        from plane.orchestration.models import WorkflowDefinition as WD
        proj = Project.objects.create(
            name="two-human-p", identifier="HRTWO", workspace=self.ws, created_by=self.owner)
        ProjectMember.objects.create(
            workspace=self.ws, project=proj, member=self.owner, role=20, is_active=True)
        two = {"version": 1, "nodes": [
            {"id": "first", "type": "human_confirm", "data": {"name": "first"}},
            {"id": "second", "type": "human_confirm", "data": {"name": "second"}},
        ], "edges": [{"source": "first", "target": "second"}]}
        wf = WD.objects.create(project=proj, name="two-human", created_by=self.owner)
        _wf.update_draft(workflow=wf, user_id=self.owner.id, draft=two)
        _wf.save_draft_version(workflow=wf, user_id=self.owner.id)
        v = _wf.finish_publish(
            version=_wf.start_publish(workflow=wf, user_id=self.owner.id),
            engine_deploy_ref={"dag": "z"})
        issue = Issue.objects.create(project=proj, name="two human card", created_by=self.owner)
        binding = services.bind_project(
            project=proj, team=self.team, user_id=self.owner.id, is_admin=True, workflow_version=v)
        ex = start_execution(issue=issue, binding=binding, user_id=self.owner.id)
        NRR.objects.create(execution=ex, node_key="first_0",
                           status=NRR.Status.SUCCESS, attempt=1, result={"output": "v1"})
        NRR.objects.create(execution=ex, node_key="second_1",
                           status=NRR.Status.RUNNING, attempt=1)
        ex.business_status = "waiting_human"
        ex.save(update_fields=["business_status"])
        on_human_handoff(execution_id=ex.id, event_id="handoff:first2",
                         member=None, node_ref="second_1")
        approval = BusinessApproval.objects.get(
            execution=ex, node_ref="second_1", result=BusinessApproval.Result.PENDING)
        r = self._answer(approval, "rejected", "gross weight mismatch")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")  # clear 准备中
        self._finish_rerun(ex)
        on_human_handoff(execution_id=ex.id, event_id="handoff:first:redo",
                         member=None, node_ref="first_0")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "waiting_human")  # 退回后仍等人
        first = NRR.objects.get(execution=ex, node_key="first_0")
        self.assertEqual(first.status, NRR.Status.WAITING_HUMAN)
        self.assertIsNone((first.result or {}).get("output"))  # 旧产出作废
        self.assertIn("gross weight mismatch", first.result["handback"]["reason"])
        second = NRR.objects.get(execution=ex, node_key="second_1")
        self.assertEqual(second.status, NRR.Status.PENDING)
        reopened = BusinessApproval.objects.get(
            execution=ex, node_ref="first_0", result=BusinessApproval.Result.PENDING)
        from plane.orchestration.views import _approval_json
        self.assertEqual(_approval_json(reopened)["returnNote"]["kind"], "return")
        self.assertIn("gross weight mismatch", _approval_json(reopened)["returnNote"]["reason"])

    def test_approve_records_note_for_downstream(self):
        ex, approval = self._waiting_confirm()
        r = self._answer(approval, "approved", "confirm gross 480")
        self.assertEqual(r.status_code, 200, r.content)
        confirm = NodeRuntimeRecord.objects.get(execution=ex, node_key="confirm_1")
        self.assertIn("gross 480", (confirm.result or {}).get("output", ""))
        # 12-08 单一真值：答复不再投影成评论（拍板备注落节点 output 供下游）
        self.assertFalse(IssueComment.objects.filter(
            issue=ex.issue, actor=self.owner, comment_stripped__contains="gross 480").exists())
        # 作答人落事实源（决策气泡显成员名/判「我 vs 他人」）
        approval.refresh_from_db()
        self.assertEqual(approval.answered_by, self.owner)

    def test_start_human_waits_while_upstream_running(self):
        """驳回重做期间 sensor 重打 start：上游在跑不重建审批，确认节点回 PENDING。"""
        ex, approval = self._waiting_confirm()
        # 驳回已答（redo 由作答端点触发，此处直调服务模拟）
        from django.utils import timezone as dj_tz
        approval.result = BusinessApproval.Result.REJECTED
        approval.answered_at = dj_tz.now()
        approval.save(update_fields=["result", "answered_at"])
        from plane.orchestration.execution import on_human_redo
        on_human_redo(execution_id=ex.id, node_ref="confirm_1",
                      feedback="fix gross weight", event_id="redo:t1")
        # 旧审批已答，重打 start（sensor 语义）
        from django.test import Client
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "hr-token"
        ex.engine_run_ref = str(ex.id)
        ex.save(update_fields=["engine_run_ref"])
        client = Client()
        r = client.post(
            f"/api/internal/workflow-runs/{ex.id}/nodes/confirm_1/start/",
            {"eventId": "start:2", "eventType": "node.started", "attempt": 2,
             "payload": {"nodeKey": "confirm_1"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="hr-token")
        self.assertEqual(r.status_code, 200, r.content)
        confirm = NodeRuntimeRecord.objects.get(execution=ex, node_key="confirm_1")
        self.assertEqual(confirm.status, NodeRuntimeRecord.Status.PENDING)
        # 未新建审批（旧审批已答，无新 pending）
        self.assertFalse(BusinessApproval.objects.filter(
            execution=ex, node_ref="confirm_1", result=BusinessApproval.Result.PENDING).exists())
