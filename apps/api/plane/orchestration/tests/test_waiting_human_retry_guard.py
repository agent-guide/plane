# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""等待人工答复不是失败：waiting_human 且确认卡未答的步骤不得进入失败重试。

2026-12-29 生产实证（IMP-97 任务单33 / IMP-81 任务单29）：数字员工带着用户答复
跑完一轮、又以提问收尾，节点已 waiting_human；随后这一轮被按失败处理，引擎
立刻安排 failure_retry——重试在等待答复期间真的执行了业务操作（update_draft、
bash），之后几轮被网关秒拒（502 turn failed），把本来在等答复的步骤标成失败。
本文件锁住两道闸：

- worker：这一轮以错误结束时，节点已在等待且确认卡未答 → 保留等待，不改状态、
  不抛给引擎重试；没有未答确认卡的等待是脏状态，不在保护范围。
- /start：等待中且确认卡未答 → 原样返回 waiting_human，不重派、不推进 attempt；
  没有未答确认卡的等待照常重驱，给历史脏状态恢复出路。
"""

import os
from unittest import mock

from django.test import Client

from plane.orchestration import worker
from plane.orchestration.agent_turn import AgentTurnError
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord

from .test_agent_ask import AgentAskTestBase

NODE = "analyze_0"


class WaitingHumanRetryGuardTestBase(AgentAskTestBase):
    def _waiting_record(self, *, with_approval=True):
        ex = self._running_execution()
        record = NodeRuntimeRecord.objects.create(
            execution=ex, node_key=NODE, status=NodeRuntimeRecord.Status.WAITING_HUMAN,
            attempt=1, failure_retries=0)
        if with_approval:
            BusinessApproval.objects.create(
                execution=ex, node_ref=NODE, question="请确认申报口径", free_text=True)
        return ex, record


class WorkerErrorWhileWaitingTests(WaitingHumanRetryGuardTestBase):
    def _invoke_with_error(self, ex, *, expect_raise=False):
        with mock.patch.object(worker, "_agent_invoke_inner",
                               side_effect=AgentTurnError("agent_error", "agent turn error: turn failed")):
            if expect_raise:
                # 不在保护范围的失败：状态落 RETRYING/FAILED 后原样上抛，交引擎重试
                with self.assertRaises(AgentTurnError):
                    worker.handle_agent_invoke(execution_id=str(ex.id), node_key=NODE, attempt=2)
            else:
                worker.handle_agent_invoke(execution_id=str(ex.id), node_key=NODE, attempt=2)

    def test_error_while_waiting_keeps_waiting_and_never_retries(self):
        ex, record = self._waiting_record()
        self._invoke_with_error(ex)
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        self.assertEqual(record.failure_retries, 0, "等待中的失败不占重试预算")
        self.assertEqual(record.result, {}, "等待中的轮不把错误写进结果")

    def test_error_without_open_approval_still_goes_to_retry_ladder(self):
        ex, record = self._waiting_record(with_approval=False)
        self._invoke_with_error(ex, expect_raise=True)
        record.refresh_from_db()
        self.assertIn(record.status, (NodeRuntimeRecord.Status.RETRYING, NodeRuntimeRecord.Status.FAILED))

    def test_error_after_answer_settled_is_not_shielded(self):
        """确认卡已答（新一轮在跑）时出错，不能借旧等待状态逃避失败处理。"""
        ex, record = self._waiting_record()
        approval = BusinessApproval.objects.get(execution=ex, node_ref=NODE)
        from django.utils import timezone
        approval.answered_at = timezone.now()
        approval.save(update_fields=["answered_at"])
        self._invoke_with_error(ex, expect_raise=True)
        record.refresh_from_db()
        self.assertIn(record.status, (NodeRuntimeRecord.Status.RETRYING, NodeRuntimeRecord.Status.FAILED))


class WorkerRealTurnFailureWhileWaitingTests(WaitingHumanRetryGuardTestBase):
    """不 mock 任何内部函数：worker 真实加载执行、组装提示词、向部署端发起调用。

    测试环境没有这个数字员工的部署，调用以真实错误收场（连接失败/部署不存在），
    等价于生产上网关偶发 502 的那一类失败。验证的是完整代码路径，不是替身。
    """

    def test_real_turn_failure_while_waiting_keeps_waiting(self):
        ex, record = self._waiting_record()
        # 不抛异常 = 没有把这一轮交进失败重试梯
        worker.handle_agent_invoke(execution_id=str(ex.id), node_key=NODE, attempt=2)
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        self.assertEqual(record.failure_retries, 0)
        self.assertEqual(record.result, {})
        self.assertTrue(BusinessApproval.objects.filter(
            execution=ex, node_ref=NODE, answered_at__isnull=True).exists(), "确认卡还在，答复即可恢复")

    def test_real_turn_failure_without_open_approval_raises(self):
        ex, record = self._waiting_record(with_approval=False)
        with self.assertRaises(Exception):
            worker.handle_agent_invoke(execution_id=str(ex.id), node_key=NODE, attempt=2)
        record.refresh_from_db()
        self.assertIn(record.status, (NodeRuntimeRecord.Status.RETRYING, NodeRuntimeRecord.Status.FAILED))


class AskWaitAnswerResumeSequenceTests(WaitingHumanRetryGuardTestBase):
    """真实端点串起生产时序：提问 → 等待 → 引擎重 poke 不重派 → 答复 → 正常续跑。"""

    def test_full_sequence_through_real_endpoints(self):
        from plane.orchestration.execution import on_agent_ask
        ex = self._running_execution()
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING, attempt=1)
        on_agent_ask(execution_id=str(ex.id), event_id="guard-seq-1", node_ref=NODE, question="请确认申报口径")
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key=NODE)
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        approval = BusinessApproval.objects.get(execution=ex, node_ref=NODE)

        internal = Client()
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "test-internal-token"
        r = internal.post(
            "/api/internal/agent-teams/events/",
            {"externalEventId": f"guard-seq-started-{ex.id}", "eventType": "engine.started",
             "payload": {"executionId": str(ex.id), "engine_run_ref": f"af-seq-{ex.id[:8]}"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        r = internal.post(
            f"/api/internal/workflow-runs/af-seq-{ex.id[:8]}/nodes/{NODE}/start/",
            {"eventId": "guard-seq-poke", "eventType": "node.started", "payload": {"nodeKey": NODE}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.json()["status"], "waiting_human", "等待期间引擎重 poke 不重派")
        record.refresh_from_db()
        self.assertEqual(record.attempt, 1)

        # 用户答复：走真实作答端点，必须照常推进，不被新守卫挡住
        user = Client()
        user.force_login(self.owner)
        r = user.post(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
            {"decision": "approved", "reason": "确认，按合同金额申报"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        record.refresh_from_db()
        approval.refresh_from_db()
        self.assertIsNotNone(approval.answered_at)
        self.assertEqual(record.status, NodeRuntimeRecord.Status.RUNNING)
        self.assertIn("确认，按合同金额申报", record.human_answer)


class StartWhileWaitingTests(WaitingHumanRetryGuardTestBase):
    def setUp(self):
        self.internal = Client()
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "test-internal-token"

    def _run_ref(self, ex):
        r = self.internal.post(
            "/api/internal/agent-teams/events/",
            {"externalEventId": f"wait-guard-{ex.id}", "eventType": "engine.started",
             "payload": {"executionId": str(ex.id), "engine_run_ref": f"af-wait-{ex.id[:8]}"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        return f"af-wait-{ex.id[:8]}"

    def _start(self, run_ref):
        return self.internal.post(
            f"/api/internal/workflow-runs/{run_ref}/nodes/{NODE}/start/",
            {"eventId": f"{run_ref}:{NODE}:start", "eventType": "node.started",
             "payload": {"nodeKey": NODE}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")

    def test_start_with_open_approval_returns_waiting_without_redriving(self):
        ex, record = self._waiting_record()
        run_ref = self._run_ref(ex)
        r = self._start(run_ref)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["status"], "waiting_human")
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        self.assertEqual(record.attempt, 1, "不推进 attempt，不产生新一轮")
        self.assertEqual(record.failure_retries, 0)
        self.assertEqual(record.attempts, [], "不写失败重试快照")

    def test_start_without_open_approval_redrives_stale_waiting(self):
        ex, record = self._waiting_record(with_approval=False)
        run_ref = self._run_ref(ex)
        r = self._start(run_ref)
        self.assertEqual(r.status_code, 200, r.content)
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.RUNNING)
