# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""错误可见性回归（11-25 用户盲盒实证，出口报关单-邮箱）：

- 重试耗尽时传感器上报的 "retries exhausted" 不再整份覆盖节点结果——
  保留 worker 先前写入的 error_normalized（真因），终局文案人话化
- 上游断流/超时（context deadline exceeded / Client.Timeout / stream chunk）
  归一化为 timeout 码 + 固定人话 detail——用户可自行判断稍后重试
"""

from django.test import Client, TestCase

from plane.orchestration.tests.test_worker_endpoints import StartExecutionTestBase
from plane.orchestration.models import NodeRuntimeRecord
from plane.orchestration.execution import start_execution
from plane.orchestration.worker import AgentTurnError, _normalize_agent_error

NODE_KEY = "agent_1_0"


class UpstreamTimeoutNormalizationTests(TestCase):
    """错误码契约（错误面设计 A.6-5，2026-12-04 文本反推废除后）：

    - 结构化 error_type=timeout（网关归一化职责）→ timeout 码
    - 上游 JSON 契约 {error_type} 直映射
    - 纯文本异常（无结构化）→ agent_error 兜底——文本嗅探（"context deadline
      exceeded" in lower 猜码）已废除，网关漏归一化在网关修，不在消费端猜
    """

    def test_structured_timeout_maps_to_timeout(self):
        exc = AgentTurnError(
            "timeout",
            "agent turn error: context deadline exceeded while reading body")
        self.assertEqual(_normalize_agent_error(exc)["code"], "timeout")

    def test_unstructured_code_falls_back_to_agent_error(self):
        # 网关只给了笼统 turn_failed 码 + 超时样文本：不再嗅探文本改判 timeout
        exc = AgentTurnError(
            "turn_failed",
            "agent turn error: context deadline exceeded (Client.Timeout)",
            detail={"error_type": "turn_failed",
                    "message": "context deadline exceeded (Client.Timeout)"})
        self.assertEqual(_normalize_agent_error(exc)["code"], "agent_error")

    def test_upstream_json_error_type_contract(self):
        class _FakeExc(Exception):
            def __str__(self):
                return '{"error_type": "timeout", "message": "upstream timed out"}'
        self.assertEqual(_normalize_agent_error(_FakeExc())["code"], "timeout")

    def test_plain_text_exception_stays_agent_error(self):
        self.assertEqual(
            _normalize_agent_error(RuntimeError("no deployment for agent x"))["code"],
            "agent_error")


class RetryExhaustedMergeTests(StartExecutionTestBase):
    """/fail 登记合并不覆盖：保留 error_normalized + retries exhausted 人话化。"""

    def setUp(self):
        self.internal = Client()

    def _start_with_run_ref(self, execution) -> str:
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "test-internal-token"
        r = self.internal.post(
            "/api/internal/agent-teams/events/",
            {"externalEventId": f"errvis-{execution.id}", "eventType": "engine.started",
             "payload": {"executionId": execution.id, "engine_run_ref": "af-run-errvis"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        return "af-run-errvis"

    def test_fail_preserves_error_normalized_and_humanizes_exhausted(self):
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        record = NodeRuntimeRecord.objects.create(
            execution=ex, node_key=NODE_KEY, status=NodeRuntimeRecord.Status.RETRYING,
            attempt=2, failure_retries=1, engine_token="sensor-token",
            result={"error": "agent turn error: ...upstream...",
                    "error_normalized": {"code": "timeout",
                                          "detail": "模型服务响应中断（上游不稳定），稍后重试通常可恢复"}})
        run_ref = self._start_with_run_ref(ex)
        # 传感器上报：/start 拒绝（retries exhausted）→ raise → 回调 POST fail
        r = self.internal.post(
            f"/api/internal/workflow-runs/{run_ref}/nodes/{NODE_KEY}/fail/",
            {"eventId": f"sensor-fail:{run_ref}:{NODE_KEY}", "engineToken": "sensor-token",
             "result": {"error": f"节点 {NODE_KEY} 运行失败：retries exhausted", "timeout": False}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="test-internal-token")
        self.assertEqual(r.status_code, 200, r.content)
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.FAILED)
        # error_normalized 保留（不被 "retries exhausted" 文案顶掉）
        self.assertEqual(record.result["error_normalized"]["code"], "timeout")
        # 终局错误人话化：带原始原因，不再只有 "retries exhausted"
        self.assertIn("已自动重试仍失败", record.result["error"])
        self.assertIn("模型服务响应中断", record.result["error"])
