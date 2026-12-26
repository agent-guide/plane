# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""worker 切片测试：受控启动校验链 + 引擎事件入口（令牌鉴权/幂等）。"""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project
from plane.db.models.issue import Issue
from .canvas import CANVAS_SINGLE
from plane.orchestration import services, workflows
from plane.orchestration.models import (
    WorkflowDefinition,
)
from plane.orchestration.services import TeamDomainError
from plane.orchestration.execution import start_execution

User = get_user_model()


class StartExecutionTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="wk-o@test.io", username="wk-o")
        cls.ws = Workspace.objects.create(name="wkws", slug="wkws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        cls.project = Project.objects.create(name="wkp", identifier="WKPORCH", workspace=cls.ws, created_by=cls.owner)
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.owner.id, is_admin=True, name="启动团队")
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="human", role="dev", user_ref=cls.owner.id)
        # 名册校验（成员收敛 §3.1）：夹具 AI 节点引用 agent:t1:analyst，需在册
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent", role="analyst", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)
        cls.workflow = WorkflowDefinition.objects.create(project=cls.project, name="启动流程", created_by=cls.owner)
        workflows.update_draft(workflow=cls.workflow, user_id=cls.owner.id, draft=CANVAS_SINGLE)
        v = workflows.save_draft_version(workflow=cls.workflow, user_id=cls.owner.id)
        publishing = workflows.start_publish(workflow=cls.workflow, user_id=cls.owner.id)
        cls.version = workflows.finish_publish(version=publishing, engine_deploy_ref={"dag": "x"})
        cls.issue = Issue.objects.create(project=cls.project, name="启动用工作项", created_by=cls.owner)
        cls.binding = services.bind_project(
            project=cls.project, team=cls.team, user_id=cls.owner.id, is_admin=True, workflow_version=cls.version)


class StartExecutionChainTests(StartExecutionTestBase):
    def test_happy_path_frozen_context_and_outbox(self):
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(ex.business_status, "queued")
        self.assertEqual(ex.frozen_context["teamId"], str(self.team.id))
        self.assertEqual(ex.frozen_context["members"][0]["kind"], "human")
        from .conftest import DEFERRED
        task_name, payload, _lock = DEFERRED[f"start:{ex.id}"]
        self.assertEqual(task_name, "orchestration.engine_start")
        self.assertEqual(payload["workflowVersionId"], str(self.version.id))

    def test_conflict_on_second_active(self):
        start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        with self.assertRaises(TeamDomainError) as c:
            start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(c.exception.code, "execution_conflict")

    def test_rejected_when_team_inactive(self):
        services.archive_team(team=self.team, is_admin=True)
        with self.assertRaises(TeamDomainError) as c:
            start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(c.exception.code, "agent_team_inactive")

    def test_rejected_when_no_enabled_member(self):
        from plane.orchestration.models import AgentTeamMember
        # 构造异常态（绕过服务层末位防护）：库级直改
        AgentTeamMember.objects.filter(team=self.team).update(enabled=False)
        with self.assertRaises(TeamDomainError) as c:
            start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        self.assertEqual(c.exception.code, "agent_team_empty")


class EngineEventEndpointTests(StartExecutionTestBase):
    def setUp(self):
        self.internal = Client()
        self.user_client = Client()
        self.user_client.force_login(self.owner)

    def test_token_required(self):
        r = self.internal.post("/api/internal/agent-teams/events/", {"eventType": "engine.started"}, content_type="application/json")
        self.assertIn(r.status_code, (401, 403))

    def test_with_token_full_flow(self):
        with self.settings():
            import os
            os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "test-internal-token"
            ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
            r = self.internal.post(
                "/api/internal/agent-teams/events/",
                {"externalEventId": "af-live-1", "eventType": "engine.started",
                 "payload": {"executionId": ex.id, "engine_run_ref": "af-run-9"}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
            self.assertEqual(r.status_code, 200, r.content)
            self.assertEqual(r.json()["status"], "applied")
            ex.refresh_from_db()
            self.assertEqual(ex.business_status, "running")
            # 重复投递幂等
            r2 = self.internal.post(
                "/api/internal/agent-teams/events/",
                {"externalEventId": "af-live-1", "eventType": "engine.started",
                 "payload": {"executionId": ex.id, "engine_run_ref": "af-run-9"}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
            self.assertEqual(r2.json()["status"], "skipped")


class DagNodeFailEndpointTests(StartExecutionTestBase):
    """C5 一期：节点失败登记 + 失败原因上卡片（不再「悄悄失败」）。"""

    def setUp(self):
        self.internal = Client()

    def _start_with_run_ref(self) -> str:
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "test-internal-token"
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        r = self.internal.post(
            "/api/internal/agent-teams/events/",
            {"externalEventId": "fail-setup-1", "eventType": "engine.started",
             "payload": {"executionId": ex.id, "engine_run_ref": "af-run-fail"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        from plane.orchestration.models import NodeRuntimeRecord
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="agent_1_0", engine_token="sensor-token")
        return ex

    def test_fail_registers_record_settles_and_comments_reason(self):
        from plane.db.models.issue import IssueComment
        from plane.orchestration.models import NodeRuntimeRecord
        ex = self._start_with_run_ref()
        r = self.internal.post(
            "/api/internal/workflow-runs/af-run-fail/nodes/agent_1_0/fail/",
            {"eventId": "sensor-fail:af-run-fail:agent_1_0", "engineToken": "sensor-token",
             "result": {"error": "node agent_1_0 wait timed out (7 days), execution stopped", "timeout": True}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        ex.refresh_from_db()
        # 11-23 修正（112102 事故）：节点失败只记节点状态，不再直接判执行终态
        # ——执行终态唯一由引擎 DAG run 终局决定（DAG 级回调 + 对账兜底）
        self.assertEqual(ex.business_status, "running")
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="agent_1_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.FAILED)
        self.assertIn("timed out", record.result["error"])
        # 失败原因以在牌团队助手身份落到卡片评论
        comment = IssueComment.objects.filter(issue=ex.issue).first()
        self.assertIsNotNone(comment)
        self.assertIn("timed out", comment.comment_html)
        self.assertTrue(comment.actor.is_bot)

    def test_repeat_fail_does_not_duplicate_comment(self):
        from plane.db.models.issue import IssueComment
        ex = self._start_with_run_ref()
        for _ in range(2):
            self.internal.post(
                "/api/internal/workflow-runs/af-run-fail/nodes/agent_1_0/fail/",
                {"eventId": "sensor-fail:af-run-fail:agent_1_0", "engineToken": "sensor-token",
                 "result": {"error": "boom"}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(
            IssueComment.objects.filter(issue=ex.issue, comment_html__contains="failure-notice:").count(), 1)
    def test_dispatch_retry_does_not_comment_before_final_outcome(self):
        from unittest.mock import patch
        self._start_with_run_ref()
        definition = {
            "nodes": [{"key": "agent_1_0", "type": "condition"}, {"key": "next_1", "type": "human_approval"}],
            "edges": [{"source": "agent_1_0", "target": "next_1", "label": "普通"}],
        }
        with (
            patch("plane.orchestration.execution_context.frozen_definition", return_value=definition),
            patch("plane.orchestration.execution_context.comment_failure") as notify,
        ):
            response = self.internal.post(
                "/api/internal/workflow-runs/af-run-fail/nodes/agent_1_0/fail/",
                {"eventId": "sensor-fail:af-run-fail:agent_1_0", "engineToken": "sensor-token",
                 "result": {"error": "condition reply matches no branch: 处理完成。",
                            "error_normalized": {"code": "branch_unmatched"}}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(response.status_code, 200, response.content)
        notify.assert_not_called()

    def test_dispatch_terminal_failure_uses_final_outcome_notification(self):
        from unittest.mock import patch
        self._start_with_run_ref()
        definition = {
            "nodes": [{"key": "agent_1_0", "type": "condition"}, {"key": "next_1", "type": "human_approval"}],
            "edges": [{"source": "agent_1_0", "target": "next_1", "label": "普通"}],
        }
        with (
            patch("plane.orchestration.execution_context.frozen_definition", return_value=definition),
            patch("plane.orchestration.execution_context.comment_failure") as notify,
        ):
            response = self.internal.post(
                "/api/internal/workflow-runs/af-run-fail/nodes/agent_1_0/fail/",
                {"eventId": "sensor-fail:af-run-fail:agent_1_0", "engineToken": "sensor-token",
                 "result": {"error": "retries exhausted: condition reply matches no branch",
                            "error_normalized": {"code": "branch_unmatched"}}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(response.status_code, 200, response.content)
        notify.assert_called_once()
        self.assertEqual(notify.call_args.kwargs["outcome"], "dispatch_failed")
        self.assertEqual(notify.call_args.kwargs["failure_code"], "branch_unmatched")
    def test_dispatch_terminal_comment_is_friendly_and_hides_raw_error(self):
        from plane.db.models import IssueComment
        from plane.orchestration.execution_context import comment_failure
        ex = self._start_with_run_ref()
        comment_failure(
            execution=ex, node_key="agent_1_0",
            result={"error": "condition reply matches no branch: 处理完成。",
                    "error_normalized": {"code": "branch_unmatched"}},
            outcome="dispatch_failed", failure_code="branch_unmatched")
        content = IssueComment.objects.get(issue=ex.issue).comment_stripped
        payload = IssueComment.objects.get(issue=ex.issue).comment_json
        self.assertEqual(payload["type"], "dispatch_result")
        self.assertEqual(payload["attrs"], {"outcome": "terminal", "failureCode": "branch_unmatched"})
        self.assertIn("Dispatch failed", content)
        self.assertIn("Retry the work item", content)
        self.assertNotIn("condition reply", content)
        self.assertNotIn("数字员工", content)


class EngineStartFailureSurfacingTests(StartExecutionTestBase):
    """11-23 定案：engine_start 失败必须上浮——执行终态化 + 失败原因回写卡片评论，
    不允许永远「排队中」静默挂死。"""

    def test_start_failure_marks_execution_failed_and_comments(self):
        from plane.orchestration.tasks import engine_start_task
        from plane.db.models import IssueComment
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        # 用不存在的版本 id 触发启动失败（版本查不到 → 异常 → 上浮路径）
        with self.assertRaises(Exception):
            engine_start_task(executionId=ex.id, workflowVersionId="nonexistent-version")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "failed")
        notice = IssueComment.objects.filter(
            issue=self.issue, comment_html__contains=f"failure-notice:{ex.id}:engine_start")
        self.assertTrue(notice.exists(), "失败原因未回写卡片评论")
        self.assertIn("启动失败", notice.first().comment_html)

    def test_start_failure_does_not_touch_terminal_execution(self):
        from plane.orchestration.tasks import engine_start_task
        from plane.orchestration.execution import on_engine_terminal
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        on_engine_terminal(execution_id=ex.id, event_id=f"t:{ex.id}",
                           engine_status="cancelled")
        # 已终局的执行：上浮路径不得再改状态（幂等保护）
        with self.assertRaises(Exception):
            engine_start_task(executionId=ex.id, workflowVersionId="nonexistent-version")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "cancelled")


class AirflowClientTokenRenewalTests(TestCase):
    """11-23 定案：凭证换票 + 401 自动续签（静态 token 过期事故根治）。"""

    def _client(self):
        from plane.orchestration.worker import AirflowClient
        return AirflowClient("http://af.test", username="admin", password="pw")

    @staticmethod
    def _jwt(exp: float) -> str:
        import base64, json
        def seg(d):
            b = base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=")
            return b.decode()
        return f"{seg({'alg': 'HS512'})}.{seg({'exp': exp})}.sig"

    def test_mints_token_on_first_call(self):
        import json as _json
        from unittest.mock import patch
        from plane.orchestration import worker as w
        c = self._client()
        fresh = self._jwt(9999999999)
        class _Resp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self):
                return _json.dumps({"access_token": fresh}).encode()
        with patch.object(w._local_opener, "open", return_value=_Resp()):
            ok = c._refresh_token(force=True)
        self.assertTrue(ok)
        self.assertEqual(c._token, fresh)

    def test_static_token_no_creds_keeps_old(self):
        from plane.orchestration.worker import AirflowClient
        c = AirflowClient("http://af.test", token="static-tok")
        # 无凭证：签发链不触发，旧票原样保留（可用性由返回 True 表达）
        self.assertTrue(c._refresh_token(force=True))
        self.assertEqual(c._token, "static-tok")

    def test_jwt_exp_parse_and_margin(self):
        import time
        c = self._client()
        self.assertEqual(c._jwt_exp(self._jwt(123.0)), 123.0)
        self.assertEqual(c._jwt_exp("not-a-jwt"), 0.0)

    def test_singleton_client_cached(self):
        import os
        os.environ.setdefault("ORCHESTRATION_AIRFLOW_BASE_URL", "http://af.test")
        os.environ["ORCHESTRATION_AIRFLOW_USERNAME"] = "admin"
        os.environ["ORCHESTRATION_AIRFLOW_PASSWORD"] = "pw"
        import plane.orchestration.worker as w
        w._cached_airflow_client = None
        try:
            self.assertIs(w.airflow_client_from_env(), w.airflow_client_from_env())
        finally:
            w._cached_airflow_client = None
