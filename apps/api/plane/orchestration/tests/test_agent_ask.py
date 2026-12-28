# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""agent 能力化求助测试（2026-11-05 定案）：AI 节点执行中缺数据 →
waiting_human + 自由文本审批；答复 → 同节点重跑（attempt+1 + 答复注入
agent.invoke）；拒绝 → 取消执行。节点在求助时置 waiting_human（2026-11-14
起，区别于「卡死 running」，让 Airflow 观察循环区分暂停 vs 卡死），答复后
回到 running 重跑。"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project, ProjectMember
from plane.db.models.issue import Issue
from .canvas import CANVAS_SINGLE
from plane.orchestration import services, workflows
from plane.orchestration.models import BusinessApproval, WorkflowDefinition
from plane.orchestration.execution import start_execution, on_agent_ask, on_ask_answered, process_event

User = get_user_model()


class AgentAskTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="ask-o@test.io", username="ask-o")
        cls.ws = Workspace.objects.create(name="askws", slug="askws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        cls.project = Project.objects.create(name="askp", identifier="ASKORCH", workspace=cls.ws, created_by=cls.owner)
        ProjectMember.objects.create(workspace=cls.ws, project=cls.project, member=cls.owner, role=20, is_active=True)
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.owner.id, is_admin=True, name="求助团队")
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="human", role="dev", user_ref=cls.owner.id)
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent", role="analyst",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)
        cls.workflow = WorkflowDefinition.objects.create(project=cls.project, name="求助流程", created_by=cls.owner)
        workflows.update_draft(workflow=cls.workflow, user_id=cls.owner.id, draft=CANVAS_SINGLE)
        v = workflows.save_draft_version(workflow=cls.workflow, user_id=cls.owner.id)
        publishing = workflows.start_publish(workflow=cls.workflow, user_id=cls.owner.id)
        cls.version = workflows.finish_publish(version=publishing, engine_deploy_ref={"dag": "x"})
        cls.issue = Issue.objects.create(project=cls.project, name="求助工作项", created_by=cls.owner)
        cls.binding = services.bind_project(
            project=cls.project, team=cls.team, user_id=cls.owner.id, is_admin=True, workflow_version=cls.version)

    def _running_execution(self):
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        ex.business_status = "running"
        ex.save(update_fields=["business_status"])
        return ex


class OnAgentAskTests(AgentAskTestBase):
    def test_ask_transitions_and_creates_freetext_approval(self):
        ex = self._running_execution()
        out = on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="missing gross weight, please supply")
        self.assertEqual(out.business_status, "waiting_human")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        self.assertTrue(approval.free_text)
        self.assertEqual(approval.question, "missing gross weight, please supply")
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)

    def test_ask_idempotent_no_duplicate_approval(self):
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q1")
        on_agent_ask(execution_id=ex.id, event_id="ask:2", node_ref="analyze_0", question="q2")
        self.assertEqual(BusinessApproval.objects.filter(execution=ex, node_ref="analyze_0").count(), 1)

    def test_ask_via_process_event(self):
        ex = self._running_execution()
        result = process_event(external_event_id="evt-ask-1", event_type="engine.agent_ask",
                               payload={"executionId": ex.id, "nodeKey": "analyze_0", "question": "missing invoice no"})
        self.assertEqual(result["status"], "applied")
        self.assertTrue(BusinessApproval.objects.filter(execution=ex, node_ref="analyze_0", free_text=True).exists())

    def test_ask_marks_node_waiting_human(self):
        """求助 → 节点从 running 置 waiting_human（Airflow 观察循环据此区分暂停 vs 卡死）。"""
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        ex = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0", status=NodeRuntimeRecord.Status.RUNNING)
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q")
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN)

    def test_start_retry_exhausted_returns_failed(self):
        """重试上限：FAILED 且失败重派预算（failure_retries）已耗尽时，/start 不再
        重试（返回 failed，sensor 据此结束 run）。B1：预算只看 failure_retries，
        与 attempt 总序号解耦。"""
        import os
        from django.test import Client
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "ask-token"
        ex = self._running_execution()
        ex.engine_run_ref = str(ex.id)
        ex.save(update_fields=["engine_run_ref"])
        # 默认 retries=1 → failure_retries=1 已耗尽（attempt 多大都不影响）
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0", status=NodeRuntimeRecord.Status.FAILED,
            attempt=5, failure_retries=1)
        client = Client()
        r = client.post(
            f"/api/internal/workflow-runs/{ex.id}/nodes/analyze_0/start/",
            {"eventId": "evt:exhaust", "eventType": "node.started", "payload": {"nodeKey": "analyze_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="ask-token")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "failed")
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.FAILED)
        self.assertEqual(record.attempt, 5)  # 不再 +1

    def test_start_failed_retries_once(self):
        """FAILED 但失败预算未耗尽（0 < 1）→ /start 允许重试（attempt+1、
        failure_retries+1）。"""
        import os
        from django.test import Client
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "ask-token"
        ex = self._running_execution()
        ex.engine_run_ref = str(ex.id)
        ex.save(update_fields=["engine_run_ref"])
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0", status=NodeRuntimeRecord.Status.FAILED, attempt=1)
        client = Client()
        r = client.post(
            f"/api/internal/workflow-runs/{ex.id}/nodes/analyze_0/start/",
            {"eventId": "evt:retry", "eventType": "node.started", "payload": {"nodeKey": "analyze_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="ask-token")
        self.assertEqual(r.status_code, 200, r.content)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.RUNNING)
        self.assertEqual(record.attempt, 2)  # 已 +1
        self.assertEqual(record.failure_retries, 1)  # 失败重派消耗 1 次预算

    def test_answer_rerun_does_not_consume_retry_budget(self):
        """B1 核心语义：问询-答复驱动的重跑不占失败重派预算（failure_retries
        清零、attempt 照常推进），失败重派且带最近答复。"""
        import os
        from django.test import Client
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "ask-token"
        ex = self._running_execution()
        ex.engine_run_ref = str(ex.id)
        ex.save(update_fields=["engine_run_ref"])
        # 答复前已用掉全部预算（retries=1）
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0", status=NodeRuntimeRecord.Status.WAITING_HUMAN,
            attempt=2, failure_retries=1)
        from plane.orchestration.execution import on_agent_ask
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "gross weight 480 KGM"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(record.attempt, 3)          # 总序号推进（幂等键/线程保鲜）
        self.assertEqual(record.failure_retries, 0)  # 预算清零——答复=新一轮
        self.assertIn("gross weight 480 KGM", record.human_answer)
        # 答复后偶发失败 → 自动重派仍可用，且答复随行不丢
        record.status = NodeRuntimeRecord.Status.FAILED
        record.save(update_fields=["status"])
        r2 = client.post(
            f"/api/internal/workflow-runs/{ex.id}/nodes/analyze_0/start/",
            {"eventId": "evt:after-answer", "eventType": "node.started", "payload": {"nodeKey": "analyze_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="ask-token")
        self.assertEqual(r2.status_code, 200, r2.content)
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.RUNNING)
        self.assertEqual(record.failure_retries, 1)  # 这次失败重派才消耗预算
        from .conftest import DEFERRED
        payloads = [v[1] for v in DEFERRED.values() if v[0] == "orchestration.agent_invoke"]
        self.assertTrue(any("gross weight 480 KGM" in (p.get("humanAnswer") or "") for p in payloads))


class AskAnsweredTests(AgentAskTestBase):
    def test_answered_returns_running(self):
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q")
        out = on_ask_answered(execution_id=ex.id, event_id="approval:x")
        self.assertEqual(out.business_status, "running")

    def test_answer_api_enqueues_rerun_with_human_answer(self):
        from django.test import Client
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="缺少毛重")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "gross weight 96 KGM"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.APPROVED)
        self.assertEqual(approval.reason, "gross weight 96 KGM")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
        from .conftest import DEFERRED
        payloads = [v[1] for v in DEFERRED.values() if v[0] == "orchestration.agent_invoke"]
        p = payloads[-1]
        self.assertEqual(p["nodeKey"], "analyze_0")
        self.assertEqual(p["attempt"], 2)
        self.assertIn("gross weight 96 KGM", p["humanAnswer"])

    def test_two_steps_asking_at_once_can_both_be_answered(self):
        """12-21 生产回归实证：两个数字员工同时提问，答完第一个后执行回到 running，
        再答第二个不能报错——两个步骤都要带着答复重跑。"""
        from django.test import Client
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        step = lambda key, x: {"id": key, "type": "agent", "position": {"x": x, "y": 0},
                               "data": {"name": key, "prompt": key, "expertId": "agent:t1:analyst"}}
        workflows.update_draft(workflow=self.workflow, user_id=self.owner.id, draft={"version": 1, "nodes": [
            step("analyze", 0), step("report", 240)],
            "edges": [{"id": "e1", "source": "analyze", "target": "report"}]})
        workflows.save_draft_version(workflow=self.workflow, user_id=self.owner.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=self.workflow, user_id=self.owner.id), engine_deploy_ref={"dag": "x"})
        self.binding.workflow_version = version
        self.binding.save(update_fields=["workflow_version", "updated_at"])
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="缺毛重")
        on_agent_ask(execution_id=ex.id, event_id="ask:2", node_ref="report_1", question="缺目的港")
        client = Client()
        client.force_login(self.owner)
        answers = {"analyze_0": "毛重 96 KGM", "report_1": "目的港汉堡"}
        for node_ref, text in answers.items():
            approval = BusinessApproval.objects.get(execution=ex, node_ref=node_ref)
            r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                            {"decision": "approved", "reason": text}, content_type="application/json")
            self.assertEqual(r.status_code, 200, r.content)
            approval.refresh_from_db()
            self.assertEqual(approval.result, BusinessApproval.Result.APPROVED, node_ref)
            ex.refresh_from_db()
            self.assertEqual(ex.business_status, "running")
        from .conftest import DEFERRED
        reruns = {v[1]["nodeKey"]: v[1]["attempt"] for v in DEFERRED.values() if v[0] == "orchestration.agent_invoke"}
        self.assertEqual(reruns, {"analyze_0": 2, "report_1": 2}, reruns)
        for node_ref in answers:
            self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key=node_ref).attempt, 2)

    def test_an_answer_on_a_finished_run_is_refused_and_the_question_stays_open(self):
        from django.test import Client
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="缺毛重")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        ex.business_status = "cancelled"
        ex.save(update_fields=["business_status"])
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "毛重 96 KGM"}, content_type="application/json")
        self.assertEqual(r.status_code, 409, r.content)
        self.assertEqual(r.json()["code"], "execution_resume_conflict")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING, "a refused answer must not close the question")

    def test_answer_reject_cancels_execution(self):
        from django.test import Client
        from plane.orchestration.state_machine import TERMINAL_STATUSES
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="缺少毛重")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "rejected", "reason": "wont supply"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        self.assertIn(ex.business_status, TERMINAL_STATUSES)
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.REJECTED)

    def test_answer_marks_node_running(self):
        """答复 → 节点从 waiting_human 回到 running（重跑），观察循环继续等其终态。"""
        from django.test import Client
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        ex = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0", status=NodeRuntimeRecord.Status.RUNNING)
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "96 KGM"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.RUNNING)

    def test_answer_persists_round_started_at(self):
        """12-08 因果排序回归：答复（ask_answer 重跑）重置 round_started_at 必须
        落库——旧 save(update_fields=...) 漏了该字段，重跑轮 startedAt 停在上一轮
        开始时刻，前端把「补充后重做」排到「答复」之前（HDS56201-16 实测）。
        此处断言答复后 round_started_at 从旧值推进到新时刻。"""
        from datetime import timedelta
        from django.test import Client
        from django.utils import timezone as dj_tz
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        ex = self._running_execution()
        old_start = dj_tz.now() - timedelta(hours=1)
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="analyze_0",
            status=NodeRuntimeRecord.Status.WAITING_HUMAN,
            round_started_at=old_start)
        on_agent_ask(execution_id=ex.id, event_id="ask:1", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "96 KGM"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="analyze_0")
        # 答复后 round_started_at 必须推进（> 旧值），否则重跑轮 startedAt 错位
        self.assertIsNotNone(record.round_started_at)
        self.assertGreater(record.round_started_at, old_start)


class AnswerCommentVisibilityTests(AgentAskTestBase):
    """C2/C3（2026-11-15）：答答回写卡评论（团队可见）+ 重跑后 bot 采纳回执。"""

    def test_answer_writes_card_comment_with_actor(self):
        """12-08 单一真值：答复不再投影成评论——reason 落审批，不写评论。"""
        from django.test import Client
        from plane.db.models import IssueComment
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:c2", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "gross weight 480 KGM"},
                        content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(IssueComment.objects.filter(issue=ex.issue, actor=self.owner).count(), 0)
        approval.refresh_from_db()
        self.assertEqual(approval.reason, "gross weight 480 KGM")

    def test_answer_links_attachments_to_comment(self):
        """12-08 单一真值：答复附件不再挂评论，纳入作答即认领（保留在审批，
        不回收、不挂 comment）。"""
        from django.test import Client
        from plane.db.models import IssueComment, FileAsset
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:c2b", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        asset = FileAsset.objects.create(
            workspace=ex.issue.workspace, attributes={"name": "spec.xml", "type": "application/xml"},
            asset="t/spec.xml", size=10, is_uploaded=True,
            entity_type="COMMENT_DESCRIPTION")
        # SQL_ASCII 测试库：中文解析块文案入 JSON 会炸，patch 为 ASCII 等价物
        from unittest.mock import patch
        client = Client()
        with patch("plane.orchestration.views.answer_attachment_results",
                   return_value=(["attachment spec.xml content: GROSS 480"],
                                 [{"id": str(asset.id), "name": "spec.xml", "status": "ok"}])):
            client.force_login(self.owner)
            r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                            {"decision": "approved", "reason": "see attached spec",
                             "attachment_ids": [str(asset.id)]},
                            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        # 不再投影评论；附件未回收、未挂评论
        self.assertEqual(IssueComment.objects.filter(issue=ex.issue, actor=self.owner).count(), 0)
        asset.refresh_from_db()
        self.assertIsNone(asset.comment_id)
        self.assertTrue(FileAsset.objects.filter(id=asset.id).exists())
        approval.refresh_from_db()
        self.assertEqual(approval.attachment_ids, [str(asset.id)])

    def _pending_approval_with_asset(self, event_id):
        from plane.db.models import FileAsset
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id=event_id, node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        asset = FileAsset.objects.create(
            workspace=ex.issue.workspace, attributes={"name": "keep.txt", "type": "text/plain"},
            asset="t/keep.txt", size=5, is_uploaded=True, entity_type="COMMENT_DESCRIPTION")
        return approval, asset

    def test_attachment_mount_roundtrip(self):
        """C7：附件挂载/卸载端点 + 序列化带出（刷新恢复的数据源）。"""
        from django.test import Client
        approval, asset = self._pending_approval_with_asset("ask:c7a")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/attachments/",
                        {"asset_id": str(asset.id)}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        approval.refresh_from_db()
        self.assertEqual(approval.attachment_ids, [str(asset.id)])
        # 序列化带出
        r2 = client.get("/api/workspaces/askws-orch/agent-teams/approvals/")
        mounted = [a for a in r2.json() if a["id"] == str(approval.id)][0]["attachments"]
        self.assertEqual(mounted[0]["name"], "keep.txt")
        # 重复挂载幂等
        client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/attachments/",
                    {"asset_id": str(asset.id)}, content_type="application/json")
        approval.refresh_from_db()
        self.assertEqual(len(approval.attachment_ids), 1)
        # 卸载
        r3 = client.delete(
            f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/attachments/?asset_id={asset.id}")
        self.assertEqual(r3.status_code, 200, r3.content)
        approval.refresh_from_db()
        self.assertEqual(approval.attachment_ids, [])

    def test_answer_merges_mounted_attachments(self):
        """C7：作答请求不带附件时，挂载值兜底合并——刷新前挂的不会漏带。"""
        from django.test import Client
        from unittest.mock import patch
        from plane.db.models import FileAsset
        approval, claimed = self._pending_approval_with_asset("ask:c7b")
        client = Client()
        client.force_login(self.owner)
        client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/attachments/",
                    {"asset_id": str(claimed.id)}, content_type="application/json")
        with patch("plane.orchestration.views.answer_attachment_results",
                   side_effect=lambda ids, *, workspace_id: (
                       [f"attachment {i} content" for i in ids],
                       [{"id": i, "name": "x", "status": "ok"} for i in ids])):
            r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                            {"decision": "approved", "reason": "go"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(r.json()["attachmentResults"]), 1)  # 请求没带，挂载值带上了
        claimed.refresh_from_db()
        self.assertIsNone(claimed.comment_id)  # 12-08：不再挂评论，纳入作答即认领（保留）
        self.assertTrue(FileAsset.objects.filter(id=claimed.id).exists())
        # 未认领回收路径由终态用例覆盖（作答合并语义=挂载即认领）

    def test_terminal_reclaims_unclaimed_mounted_assets(self):
        """C7：执行取消作废待审批时，未认领挂载附件被删除（凭据=attachment_ids）。"""
        from django.test import Client
        from plane.db.models import FileAsset
        from plane.orchestration.execution import cancel_execution
        approval, asset = self._pending_approval_with_asset("ask:c7c")
        client = Client()
        client.force_login(self.owner)
        client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/attachments/",
                    {"asset_id": str(asset.id)}, content_type="application/json")
        cancel_execution(execution=approval.execution, event_id="cancel-c7")
        self.assertFalse(FileAsset.objects.filter(id=asset.id).exists())
        approval.refresh_from_db()
        self.assertEqual(approval.attachment_ids, [])
        self.assertEqual(approval.result, BusinessApproval.Result.CANCELLED)

    def test_answer_returns_attachment_results(self):
        """C4：作答响应回告附件解析结果（ok/未上传/读取失败）。"""
        from django.test import Client
        from plane.db.models import FileAsset
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:c4", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        asset = FileAsset.objects.create(
            workspace=ex.issue.workspace, attributes={"name": "gone.xml", "type": "application/xml"},
            asset="t/missing.xml", size=10, is_uploaded=True, entity_type="COMMENT_DESCRIPTION")
        client = Client()
        client.force_login(self.owner)
        # SQL_ASCII 测试库：read_failed 的中文提示块入 JSON 会炸，patch 掉文本块、
        # 状态判定走真实路径（asset 存在但存储读不到 → read_failed；幽灵 id → not_uploaded）
        from unittest.mock import patch
        with patch("plane.orchestration.views.answer_attachment_results",
                   side_effect=lambda ids, *, workspace_id: (
                       ["attachment gone.xml: read failed"],
                       [{"id": str(asset.id), "name": "gone.xml", "status": "read_failed"},
                        {"id": "00000000-0000-0000-0000-000000000000", "name": "?", "status": "not_uploaded"}])):
            r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                            {"decision": "approved", "reason": "ok",
                             "attachment_ids": [str(asset.id), "00000000-0000-0000-0000-000000000000"]},
                            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        results = {x["id"]: x["status"] for x in r.json()["attachmentResults"]}
        self.assertEqual(results[str(asset.id)], "read_failed")
        self.assertEqual(results["00000000-0000-0000-0000-000000000000"], "not_uploaded")

    def test_answering_with_an_option_button_tells_the_agent_what_was_chosen(self):
        """点选项按钮答复：所选选项交给数字员工，也记在这张确认单上；不存在的选项被拒。"""
        from django.test import Client
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:opt", node_ref="analyze_0", question="金额是什么币种？")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        approval.options = [{"label": "人民币（CNY）", "value": None}, {"label": "美元（USD）", "value": None}]
        approval.save(update_fields=["options"])
        client = Client()
        client.force_login(self.owner)
        bad = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                          {"decision": "approved", "optionLabel": "随便写的"}, content_type="application/json")
        self.assertEqual(bad.status_code, 400, bad.content)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "optionLabel": "人民币（CNY）"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        approval.refresh_from_db()
        self.assertEqual(approval.selected_branches, ["人民币（CNY）"])
        from .conftest import DEFERRED
        payload = [v[1] for v in DEFERRED.values() if v[0] == "orchestration.agent_invoke"][-1]
        self.assertEqual(payload["humanAnswer"], "人民币（CNY）")
        from plane.orchestration.views import _execution_timeline_events
        event = next(e for e in _execution_timeline_events(ex, {}) if e["kind"] == "approval" and e["nodeKey"] == "analyze_0")
        self.assertEqual(event["chosenBranches"], ["人民币（CNY）"])

    def test_answer_is_spoken_once_by_the_agent_round(self):
        """人答复后不再补「已采纳」的系统回执：采纳说明在员工新一轮的产出里（过程流里成员只说一次）。"""
        from unittest.mock import patch
        from django.test import Client
        from plane.db.models import IssueComment
        from plane.orchestration.worker import handle_agent_invoke
        ex = self._running_execution()
        on_agent_ask(execution_id=ex.id, event_id="ask:c3", node_ref="analyze_0", question="q")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="analyze_0")
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/askws-orch/agent-teams/approvals/{approval.id}/",
                        {"decision": "approved", "reason": "gross weight 480 KGM"},
                        content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        with patch("plane.orchestration.worker._internal_node_call") as internal, patch(
                "plane.orchestration.worker.invoke_agent_node",
                return_value="结论：按毛重 480 KGM 处理。\n【采纳说明】采纳补充的毛重 480 KGM"):
            handle_agent_invoke(execution_id=ex.id, node_key="analyze_0", attempt=2,
                                human_answer="gross weight 480 KGM")
        # 采纳说明随这一轮的产出上交（过程流里员工自己的气泡），不再另发机器人回执
        self.assertIn("采纳补充的毛重 480 KGM", str(internal.call_args))
        self.assertFalse(IssueComment.objects.filter(issue=ex.issue, actor__is_bot=True).exists())
