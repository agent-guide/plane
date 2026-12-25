# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""断点续跑（copy-forward）服务层回归——2026-12-02 定案：

- resume（默认）：版本钉上一执行 frozen 版本 + 继承 SUCCESS 节点记录
- restart（显式全量）：不继承
- 无成功节点 / 版本被下架：自动回退全量（静默）
"""

from plane.orchestration.tests.test_worker_endpoints import StartExecutionTestBase
from plane.orchestration.models import (
    NodeRuntimeRecord,
    WorkflowVersion,
    WorkItemExecution,
)
from plane.orchestration.execution import start_execution


def _run_to_failed_with_success(execution, *, success_nodes=("agent_1_0",), failed_node="agent_1_1"):
    """构造终态 failed 执行：success 节点 + failed 节点。"""
    for key in success_nodes:
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key=key,
            status=NodeRuntimeRecord.Status.SUCCESS,
            attempt=1, result={"output": f"done:{key}"})
    NodeRuntimeRecord.objects.create(
        execution=execution, node_key=failed_node,
        status=NodeRuntimeRecord.Status.FAILED,
        attempt=2, result={"error": "boom"})
    execution.business_status = "failed"
    execution.save(update_fields=["business_status"])
    return execution


class ResumeExecutionTests(StartExecutionTestBase):
    def _retry(self, mode="resume"):
        return start_execution(
            issue=self.issue, binding=self.binding,
            user_id=self.owner.id, mode=mode)

    def test_resume_inherits_success_records_and_pins_version(self):
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        _run_to_failed_with_success(first)
        second = self._retry("resume")
        inherited = second.node_records.filter(status=NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(
            sorted(inherited.values_list("node_key", flat=True)), ["agent_1_0"])
        # 版本钉死上一执行的 frozen 版本（即使绑定切了新版本）
        self.assertEqual(
            second.frozen_context["workflowVersionId"], first.frozen_context["workflowVersionId"])
        # failed 节点不继承（将重跑）
        self.assertFalse(second.node_records.filter(node_key="agent_1_1").exists())

    def test_resume_inherits_completed_business_with_pending_dispatch(self):
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        NodeRuntimeRecord.objects.create(
            execution=first, node_key="agent_1_0", status=NodeRuntimeRecord.Status.FAILED,
            attempt=3, result={"output": "保留业务正文", "businessCompletedAt": "2026-12-24T00:00:00Z",
                               "dispatch": {"status": "failed", "attempt": 2, "chosenBranches": []}})
        first.business_status = "failed"
        first.save(update_fields=["business_status"])
        second = self._retry("resume")
        inherited = second.node_records.get(node_key="agent_1_0")
        self.assertEqual(inherited.status, NodeRuntimeRecord.Status.FAILED)
        self.assertEqual(inherited.attempt, 3)
        self.assertEqual(inherited.result["output"], "保留业务正文")
        self.assertEqual(inherited.result["dispatch"]["attempt"], 2)
        self.assertEqual(inherited.result["dispatch"]["failureRetries"], 0)

    def test_restart_does_not_inherit(self):
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        _run_to_failed_with_success(first)
        second = self._retry("restart")
        self.assertEqual(second.node_records.count(), 0)

    def test_resume_without_prior_success_falls_back_to_full(self):
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        # 只有失败节点，无成功节点 → 回退全量（不继承）
        NodeRuntimeRecord.objects.create(
            execution=first, node_key="agent_1_0",
            status=NodeRuntimeRecord.Status.FAILED, attempt=1,
            result={"error": "boom"})
        first.business_status = "failed"
        first.save(update_fields=["business_status"])
        second = self._retry("resume")
        self.assertEqual(second.node_records.count(), 0)

    def test_resume_pins_old_version_not_binding_current(self):
        """绑定切到新版本后重试：仍钉上一执行版本（GH re-run 原 commit 同律）。"""
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        _run_to_failed_with_success(first)
        # 发布 v2 并把绑定指过去
        v2draft = {
            "nodes": [
                {"key": "agent_1_0", "type": "ai", "prompt": "p",
                 "expertId": "agent:t1:analyst"},
                {"key": "new_node", "type": "ai", "prompt": "p",
                 "expertId": "agent:t1:analyst"},
            ],
            "edges": [],
        }
        from plane.orchestration import workflows
        from plane.orchestration.models import ProjectTeamBinding
        from .canvas import CANVAS_SINGLE
        import copy
        # 画布编辑态契约形状（canvas.py 权威）——手工裸 dict 过不了编译器
        v2draft = copy.deepcopy(CANVAS_SINGLE)
        v2draft["nodes"][0]["data"]["prompt"] = "changed"
        workflows.update_draft(workflow=self.workflow, user_id=self.owner.id, draft=v2draft)
        v2 = workflows.save_draft_version(workflow=self.workflow, user_id=self.owner.id)
        publishing = workflows.start_publish(workflow=self.workflow, user_id=self.owner.id)
        v2.status = WorkflowVersion.Status.PUBLISHED
        v2.save(update_fields=["status"])
        workflows.finish_publish(version=publishing, engine_deploy_ref={"dag": "x2"})
        ProjectTeamBinding.objects.filter(id=self.binding.id).update(workflow_version=v2)
        second = self._retry("resume")
        # 钉的是 first 的版本，不是绑定当前 v2
        self.assertEqual(
            second.frozen_context["workflowVersionId"], first.frozen_context["workflowVersionId"])

    def test_resume_skips_when_prev_version_unpublished(self):
        """上一执行版本被下架（非 published）→ 回退绑定版本、不继承。"""
        first = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        _run_to_failed_with_success(first)
        WorkflowVersion.objects.filter(id=first.frozen_context["workflowVersionId"]).update(
            status=WorkflowVersion.Status.DRAFT)
        second = self._retry("resume")
        self.assertEqual(second.node_records.count(), 0)
        self.assertEqual(
            second.frozen_context["workflowVersionId"], str(self.version.id))


class ResumeConflictTests(StartExecutionTestBase):
    def test_active_execution_blocks_retry(self):
        start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        from plane.orchestration.services import TeamDomainError
        with self.assertRaises(TeamDomainError):
            start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id, mode="resume")
