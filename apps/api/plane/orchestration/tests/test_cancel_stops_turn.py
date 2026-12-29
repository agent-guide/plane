# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""取消后运行中的数字员工必须停下（并行执行设计 §6.5，2026-12-28 修订）。

2026-12-28 生产实证：用户 15:48:37 取消执行，平台 83 毫秒内完成标记，但这一步
的数字员工又跑了 62 秒——在业务系统新建了一份草稿、成功调用了补料查询、两次
求助被拒且显示为 500。本文件锁住修复后的行为：

- 停机判定 turn_stop_reason：被跳过 / 被取消 / 执行已结束 → 该停；
- 被停下的那一轮不是失败：不改写成重试中/失败、不触发引擎重试；任何结束方式
  （停机抛错、看门狗断连导致的读异常、流以读尽收尾、空回复）都一样；
- 执行已结束时，排队中的调用命令不再发起；
- 平台工具接口（求助、补料、上传）对已结束的执行一律 409，不再抛 500。
"""

from unittest import mock

from django.test import TestCase, TransactionTestCase

from plane.orchestration import worker
from plane.orchestration.agent_turn import AgentTurnError
from plane.orchestration.execution import cancel_execution, on_agent_ask
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord
from plane.orchestration.node_stop import turn_stop_reason
from plane.orchestration.services import TeamDomainError

from .test_agent_ask import AgentAskTestBase

NODE = "analyze_0"


class _CancelledStepBase(AgentAskTestBase):
    """一次执行里正在跑 analyze_0 的数字员工，随后被用户取消。"""

    def _cancelled(self):
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING, attempt=1)
        cancel_execution(execution=execution, event_id="cancel:test")
        return execution


class TurnStopReasonTests(_CancelledStepBase):
    def test_running_step_keeps_running(self):
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING)
        self.assertEqual(turn_stop_reason(execution.id, NODE), "")

    def test_skipped_step(self):
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.SUCCESS,
            result={"skipped": True, "skipReason": "too slow"})
        self.assertEqual(turn_stop_reason(execution.id, NODE), "skipped")

    def test_cancelled_execution(self):
        execution = self._cancelled()
        self.assertEqual(turn_stop_reason(execution.id, NODE), "cancelled")

    def test_failed_and_completed_executions_count_as_ended(self):
        for status in ("failed", "completed"):
            with self.subTest(status=status):
                execution = self._running_execution()
                NodeRuntimeRecord.objects.create(execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING)
                execution.business_status = status
                execution.save(update_fields=["business_status"])
                self.assertEqual(turn_stop_reason(execution.id, NODE), "ended")

    def test_lookup_error_never_raises(self):
        with mock.patch.object(NodeRuntimeRecord.objects, "filter", side_effect=RuntimeError("db down")):
            self.assertEqual(turn_stop_reason("missing", NODE), "")


class CancelledTurnIsNotAFailureTests(_CancelledStepBase):
    """12-28 生产：取消后那一轮的收尾路径会把已取消的节点改写成「重试中/失败」。"""

    def _record(self, execution):
        return NodeRuntimeRecord.objects.get(execution=execution, node_key=NODE)

    def test_a_turn_stopped_by_cancel_is_not_a_failure(self):
        execution = self._cancelled()
        with mock.patch.object(worker, "_agent_invoke_inner",
                               side_effect=AgentTurnError("node_cancelled", "turn stopped (cancelled)")):
            worker.handle_agent_invoke(execution_id=execution.id, node_key=NODE, attempt=1)
        record = self._record(execution)
        self.assertEqual(record.status, NodeRuntimeRecord.Status.CANCELLED, "not retried, not failed")
        self.assertNotIn("error", record.result)

    def test_a_broken_stream_after_cancel_is_not_a_failure_either(self):
        # 看门狗断连时，读已关闭的响应抛出的不是 AgentTurnError
        for error in (ValueError("I/O operation on closed file"), OSError("connection reset"),
                      AgentTurnError("gateway_unreachable", "agent turn stream failed")):
            with self.subTest(error=type(error).__name__):
                execution = self._cancelled()
                with mock.patch.object(worker, "_agent_invoke_inner", side_effect=error):
                    worker.handle_agent_invoke(execution_id=execution.id, node_key=NODE, attempt=1)
                record = self._record(execution)
                self.assertEqual(record.status, NodeRuntimeRecord.Status.CANCELLED)
                self.assertNotIn("error", record.result)

    def test_an_ordinary_failure_on_an_active_execution_is_still_a_failure(self):
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING)
        with mock.patch.object(worker, "_agent_invoke_inner",
                               side_effect=AgentTurnError("agent_error", "model exploded")):
            with self.assertRaises(AgentTurnError):
                worker.handle_agent_invoke(execution_id=execution.id, node_key=NODE, attempt=1)
        self.assertIn(
            self._record(execution).status,
            (NodeRuntimeRecord.Status.FAILED, NodeRuntimeRecord.Status.RETRYING))

    def test_a_queued_turn_is_not_started_for_a_cancelled_execution(self):
        execution = self._cancelled()
        with mock.patch.object(worker, "invoke_agent_node", return_value="late reply") as invoke:
            worker.handle_agent_invoke(execution_id=execution.id, node_key=NODE, attempt=1)
        invoke.assert_not_called()
        self.assertEqual(self._record(execution).status, NodeRuntimeRecord.Status.CANCELLED)

    def test_a_turn_cancelled_mid_flight_is_not_retried_for_an_empty_reply(self):
        # 看门狗断连后流可能以「读尽」收尾、回复为空：不得为一个已取消的执行再发起一轮
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING, attempt=1)

        def _turn_that_gets_cancelled(**kwargs):
            # 这一轮跑的过程中用户取消了执行
            cancel_execution(execution=execution, event_id="cancel:mid-flight")
            return ""

        with mock.patch.object(worker, "invoke_agent_node", side_effect=_turn_that_gets_cancelled) as invoke:
            worker._agent_invoke_inner(execution_id=execution.id, node_key=NODE, attempt=1, human_answer=None)
        self.assertEqual(invoke.call_count, 1, "the empty-reply retry must not run")
        record = NodeRuntimeRecord.objects.get(execution=execution, node_key=NODE)
        self.assertEqual(record.status, NodeRuntimeRecord.Status.CANCELLED, "the late result is not reported")
        self.assertNotIn("error", record.result)


class PlatformToolsRefuseAnEndedExecutionTests(_CancelledStepBase):
    """取消只在库里做标记，票据本身没过期：平台工具必须认执行状态并明确拒绝。"""

    def setUp(self):
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "steer-token"
        self.client.defaults["HTTP_X_ORCHESTRATION_TOKEN"] = "steer-token"

    def _headers(self):
        return {"HTTP_X_ORCHESTRATION_TOKEN": "steer-token"}

    def test_ask_on_a_cancelled_execution_is_a_clean_rejection(self):
        execution = self._cancelled()
        with self.assertRaises(TeamDomainError) as caught:
            on_agent_ask(execution_id=execution.id, event_id="ask:late", node_ref=NODE, question="still there?")
        self.assertEqual(caught.exception.code, "execution_already_terminal")
        self.assertFalse(BusinessApproval.objects.filter(execution=execution, node_ref=NODE).exists())

    def test_ask_endpoint_returns_409_for_a_cancelled_execution(self):
        # 修复前：状态机抛出未处理的 InvalidTransition → 500「求助登记失败」
        execution = self._cancelled()
        ticket = worker._issue_tool_grant(str(execution.id), NODE)
        response = self.client.post(
            "/api/internal/platform-tools/ask/", {"ticket": ticket, "question": "still there?"},
            content_type="application/json", **self._headers())
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_already_terminal")

    def test_supplements_endpoint_returns_409_for_a_cancelled_execution(self):
        execution = self._cancelled()
        ticket = worker._issue_tool_grant(str(execution.id), NODE)
        response = self.client.get(f"/api/internal/platform-tools/supplements/{ticket}/", **self._headers())
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_already_terminal")

    def test_upload_endpoint_returns_409_for_a_cancelled_execution(self):
        # 工具的实际发法：请求体是文件字节，文件名与票据走请求头
        execution = self._cancelled()
        ticket = worker._issue_tool_grant(str(execution.id), NODE)
        response = self.client.post(
            "/api/internal/platform-tools/uploads/", "a,b\n1,2".encode("utf-8"),
            content_type="text/plain; charset=utf-8",
            HTTP_X_ORCHESTRATION_FILENAME="report.csv", HTTP_X_ORCHESTRATION_TICKET=ticket,
            **self._headers())
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_already_terminal")

    def test_active_execution_is_unaffected(self):
        execution = self._running_execution()
        NodeRuntimeRecord.objects.create(execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING)
        ticket = worker._issue_tool_grant(str(execution.id), NODE)
        response = self.client.post(
            "/api/internal/platform-tools/ask/", {"ticket": ticket, "question": "need gross weight"},
            content_type="application/json", **self._headers())
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(BusinessApproval.objects.filter(execution=execution, node_ref=NODE).exists())


class WatchdogReadsCancellationAcrossThreads(TransactionTestCase):
    """看门狗在子线程里用 Django ORM 反复查询执行状态，必须读到「已取消」。

    用 TransactionTestCase（真实提交）而非 TestCase：TestCase 把每个测试包在
    未提交的事务里，子线程用不同的数据库连接读不到，会让跨线程验证失真。
    """

    def test_watchdog_thread_sees_the_cancellation(self):
        import threading
        from django.contrib.auth import get_user_model
        from plane.db.models.issue import Issue
        from plane.db.models.project import Project, ProjectMember
        from plane.db.models.workspace import Workspace, WorkspaceMember
        from plane.orchestration import services, workflows
        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import WorkflowDefinition

        User = get_user_model()
        owner = User.objects.create_user(email="wd-thread@test.io", username="wd-thread")
        ws = Workspace.objects.create(name="wd线程", slug="wd-thread-orch", owner=owner)
        WorkspaceMember.objects.create(workspace=ws, member=owner, role=20)
        project = Project.objects.create(name="wdt", identifier="WDTHREAD", workspace=ws, created_by=owner)
        ProjectMember.objects.create(workspace=ws, project=project, member=owner, role=20, is_active=True)
        team = services.create_team(workspace_id=ws.id, user_id=owner.id, is_admin=True, name="wd线程团队")
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="human", role="dev", user_ref=owner.id)
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="agent", role="analyst",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=team, user_id=owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=project, name="wd线程流程", created_by=owner)
        from .canvas import CANVAS_SINGLE
        workflows.update_draft(workflow=wf, user_id=owner.id, draft=CANVAS_SINGLE)
        v = workflows.save_draft_version(workflow=wf, user_id=owner.id)
        pub = workflows.start_publish(workflow=wf, user_id=owner.id)
        ver = workflows.finish_publish(version=pub, engine_deploy_ref={"dag": "x"})
        issue = Issue.objects.create(project=project, name="wd线程工作项", created_by=owner)
        binding = services.bind_project(project=project, team=team, user_id=owner.id, is_admin=True,
                                        workflow_version=ver)
        execution = start_execution(issue=issue, binding=binding, user_id=owner.id)
        execution.business_status = "running"
        execution.save(update_fields=["business_status"])
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING)
        seen = {}

        def watch():
            cancel_execution(execution=execution, event_id="cancel:thread")
            for _ in range(3):
                seen["reason"] = turn_stop_reason(execution.id, NODE)

        t = threading.Thread(target=watch)
        t.start()
        t.join()
        self.assertEqual(seen.get("reason"), "cancelled",
                         "看门狗子线程必须读到执行已取消")


