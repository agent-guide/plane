# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""失败后由人重试当前节点：当前执行内恢复，与整卡重新运行分离。"""
from unittest.mock import Mock, patch

from django.test import Client
from django.utils import timezone

from plane.db.models.project import ProjectMember
from plane.db.models.workspace import WorkspaceMember
from plane.orchestration.execution import on_engine_terminal, transition_execution
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord, WorkItemExecution
from plane.orchestration.node_runtime import AttemptReason, rounds_json
from plane.orchestration.reruns import handle_rerun
from plane.orchestration.state_machine import InvalidTransition
from plane.orchestration.tests.test_execution_events import ExecutionTestBase


class ManualNodeRetryTests(ExecutionTestBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        ProjectMember.objects.create(
            workspace=cls.ws, project=cls.project, member=cls.owner, role=20, is_active=True)

    def _scenario(self, status="running"):
        self.version.definition = {
            "nodes": [
                {"key": "source_0", "name": "已完成上游", "type": "ai", "order": 0},
                {"key": "failed_1", "name": "失败步骤", "type": "ai", "order": 1},
                {"key": "next_2", "name": "后续步骤", "type": "ai", "order": 2},
                {"key": "sibling_3", "name": "其他分支", "type": "ai", "order": 3},
            ],
            "edges": [
                {"source": "source_0", "target": "failed_1"},
                {"source": "failed_1", "target": "next_2"},
                {"source": "source_0", "target": "sibling_3"},
            ],
        }
        self.version.save(update_fields=["definition"])
        ex = WorkItemExecution.objects.create(
            issue=self.issue, binding=self.binding, business_status=status,
            engine_run_ref="manual-retry-run", completed_at=timezone.now() if status != "running" else None,
            frozen_context={"workflowVersionId": str(self.version.id)})
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="source_0", status=NodeRuntimeRecord.Status.SUCCESS,
            result={"output": "上游结果"})
        target = NodeRuntimeRecord.objects.create(
            execution=ex, node_key="failed_1", status=NodeRuntimeRecord.Status.FAILED, attempt=2,
            result={"error": "gateway server error", "error_normalized": {
                "code": "gateway_server_error", "detail": "turn failed"}})
        NodeRuntimeRecord.objects.create(execution=ex, node_key="next_2")
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="sibling_3",
            status=NodeRuntimeRecord.Status.SUCCESS if status == "failed" else NodeRuntimeRecord.Status.RUNNING,
            result={"output": "其他分支结果"})
        return ex, target

    def _post(self, ex, key="failed_1"):
        client = Client()
        client.force_login(self.owner)
        return client.post(
            f"/api/workspaces/{self.ws.slug}/projects/{self.project.id}/work-items/{self.issue.id}"
            f"/nodes/{key}/retry/")

    def test_retry_resets_only_the_failed_subgraph_and_preserves_its_error(self):
        ex, target = self._scenario()
        response = self._post(ex)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["id"], str(ex.id), "不新建整卡执行")
        ex.refresh_from_db()
        target.refresh_from_db()
        operation = ex.reruns.get()
        self.assertEqual(operation.kind, "manual_retry")
        self.assertEqual(set(operation.affected_node_keys), {"failed_1", "next_2"})
        self.assertEqual(target.status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(target.attempt, 3)
        self.assertEqual(target.attempts[-1]["reason"], AttemptReason.MANUAL_RETRY)
        self.assertEqual(target.attempts[-1]["errorCode"], "gateway_server_error")
        self.assertNotIn("handback", target.result, "系统失败重试不带驳回说明")
        self.assertEqual(rounds_json(target)[0]["errorDetail"], "turn failed")
        self.assertEqual(ex.node_records.get(node_key="sibling_3").status, NodeRuntimeRecord.Status.RUNNING)
        self.assertEqual(ex.node_records.get(node_key="source_0").result["output"], "上游结果")
        # 活动重跑期间重复点击只认一个操作。
        second = self._post(ex)
        self.assertEqual(second.status_code, 409, second.content)
        self.assertEqual(second.json()["code"], "rerun_conflict")
        self.assertEqual(ex.reruns.count(), 1)

    def test_failed_execution_reopens_only_through_the_dedicated_retry_path(self):
        ex, _target = self._scenario(status="failed")
        with self.assertRaises(InvalidTransition):
            transition_execution(execution=ex, target="running", event_id="ordinary-event")
        response = self._post(ex)
        self.assertEqual(response.status_code, 200, response.content)
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
        self.assertIsNone(ex.completed_at)
        self.assertEqual(ex.reruns.get().kind, "manual_retry")

    def test_only_failed_nodes_are_retryable_and_completed_or_cancelled_runs_stay_closed(self):
        ex, _target = self._scenario()
        response = self._post(ex, key="source_0")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "workflow_node_invalid")
        self.assertFalse(ex.reruns.exists())
        for status in ("completed", "cancelled"):
            other, _ = self._scenario(status=status)
            response = self._post(other)
            self.assertEqual(response.status_code, 409, response.content)
            self.assertEqual(response.json()["code"], "execution_already_terminal")
            other.refresh_from_db()
            self.assertEqual(other.business_status, status)

    def test_late_terminal_from_the_old_dag_cannot_override_an_active_manual_retry(self):
        ex, target = self._scenario(status="failed")
        response = self._post(ex)
        self.assertEqual(response.status_code, 200, response.content)
        operation = ex.reruns.get()
        operation.status = operation.Status.READY
        operation.save(update_fields=["status"])
        # clear 已 ready，但目标节点尚未/正在重跑：此前 DAG 的 failed 才此时送到。
        on_engine_terminal(execution_id=ex.id, event_id="late-old-dag-failed", engine_status="failed")
        ex.refresh_from_db()
        target.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
        self.assertEqual(target.status, NodeRuntimeRecord.Status.PENDING)
        # 本轮自身再次失败时，目标已不是活动态，真实终态仍正常结算。
        target.status = NodeRuntimeRecord.Status.FAILED
        target.save(update_fields=["status"])
        on_engine_terminal(execution_id=ex.id, event_id="current-dag-failed", engine_status="failed")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "failed")

    def test_engine_clear_can_resume_a_manual_retry_even_if_the_dag_reports_failed_again(self):
        ex, _target = self._scenario(status="failed")
        response = self._post(ex)
        self.assertEqual(response.status_code, 200, response.content)
        operation = ex.reruns.get()
        WorkItemExecution.objects.filter(id=ex.id).update(business_status="failed")
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=Mock()) as client:
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)
        client.return_value.rerun_subgraph.assert_called_once()
        self.assertEqual(client.return_value.rerun_subgraph.call_args.kwargs["task_ids"], ["failed_1", "next_2"])
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
        self.assertFalse(BusinessApproval.objects.filter(execution=ex, result="pending").exists())
