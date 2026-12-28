# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only

from plane.orchestration.models import NodeRuntimeRecord
from plane.orchestration.routing_fallback import answer_branch_selection, open_branch_selection
from plane.orchestration.services import TeamDomainError
from plane.orchestration.tests.test_execution_events import ExecutionTestBase


class BranchSelectionFallbackTests(ExecutionTestBase):
    def _routing_execution(self, mode="single"):
        self.version.definition = {
            "nodes": [
                {"key": "work_0", "type": "ai", "order": 0},
                {"key": "route_1", "type": "condition", "order": 1, "selectionMode": mode},
                {"key": "a_2", "type": "human_approval", "order": 2},
                {"key": "b_3", "type": "human_approval", "order": 3},
            ],
            "edges": [
                {"source": "work_0", "target": "route_1"},
                {"source": "route_1", "target": "a_2", "label": "普通"},
                {"source": "route_1", "target": "b_3", "label": "加急"},
            ],
        }
        self.version.save(update_fields=["definition"])
        execution = self._execution()
        NodeRuntimeRecord.objects.create(execution=execution, node_key="work_0", status="success")
        NodeRuntimeRecord.objects.create(execution=execution, node_key="route_1", status="failed")
        NodeRuntimeRecord.objects.create(execution=execution, node_key="a_2", status="pending")
        NodeRuntimeRecord.objects.create(execution=execution, node_key="b_3", status="pending")
        return execution, self.version.definition["nodes"][1]

    def test_open_is_idempotent_and_preserves_upstream_result(self):
        execution, node = self._routing_execution()
        first = open_branch_selection(execution=execution, node=node)
        second = open_branch_selection(execution=execution, node=node)
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.kind, "branch_selection")
        route = NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1")
        self.assertEqual(route.view()["status"], "waiting_human")
        self.assertEqual(route.view()["errorCode"], "branch_selection_required")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0").status, "success")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1").status, "waiting_human")

    def test_handoff_to_a_person_is_said_by_the_selection_card_only(self):
        """系统判断不了、转人工选下一步：这件事由选下一步的确认单自己说，不再另发机器人评论。"""
        from plane.db.models import IssueComment
        from plane.orchestration.models import BusinessApproval
        execution, node = self._routing_execution()
        for _ in range(2):
            open_branch_selection(execution=execution, node=node)
        self.assertEqual(BusinessApproval.objects.filter(
            execution=execution, node_ref=node["key"], kind=BusinessApproval.Kind.BRANCH_SELECTION,
            result=BusinessApproval.Result.PENDING).count(), 1, "重复触发只有一张单")
        self.assertFalse(IssueComment.objects.filter(issue=execution.issue, actor__is_bot=True).exists())

    def test_terminal_dispatch_failure_still_leaves_a_receipt(self):
        """分派重试耗尽、执行停下：保留机器回执，便于查看错误信息。"""
        from unittest.mock import patch
        from plane.db.models import IssueComment
        from plane.orchestration import services
        from plane.orchestration.node_lifecycle import fail_node
        execution, _node = self._routing_execution()
        execution.frozen_context = {"teamId": self.team.id}
        execution.save(update_fields=["frozen_context"])
        services.add_member(
            team=self.team, user_id=self.owner.id, is_admin=True, kind="agent",
            role="分派员工", agent_definition_id="agent:t1:analyst")
        bot = type(self.owner).objects.create_user(
            email="dispatch-bot@test.io", username="dispatch-bot", is_bot=True)
        with patch("plane.orchestration.bot_provisioning.ensure_bot_for_agent", return_value=bot):
            fail_node(execution=execution, node_key="route_1", attempt=1, event_id="fail:route",
                      result={"error": "retries exhausted", "error_normalized": {"code": "branch_unmatched"}})
        notice = IssueComment.objects.filter(issue=execution.issue, actor__is_bot=True).first()
        self.assertIsNotNone(notice, "最终失败仍有回执")
        self.assertEqual(notice.comment_json["type"], "dispatch_result")
        self.assertEqual(notice.comment_json["attrs"]["outcome"], "terminal")

    def test_single_choice_finishes_route_and_prunes_other_branch(self):
        execution, node = self._routing_execution()
        approval = open_branch_selection(execution=execution, node=node)
        answer_branch_selection(approval=approval, selected=["普通"])
        approval.refresh_from_db()
        self.assertEqual(approval.selected_branches, ["普通"])
        route = NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1")
        self.assertEqual(route.status, "success")
        self.assertEqual(route.result["chosenBranches"], ["普通"])
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="b_3").status, "skipped")

    def test_multiple_choice_keeps_both_branches(self):
        execution, node = self._routing_execution("multiple")
        approval = open_branch_selection(execution=execution, node=node)
        answer_branch_selection(approval=approval, selected=["普通", "加急", "普通"])
        self.assertEqual(approval.selected_branches, ["普通", "加急"])
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="b_3").status, "pending")

    def test_fallback_selection_keeps_public_and_branch_specific_outputs(self):
        execution, node = self._routing_execution("multiple")
        approval = open_branch_selection(execution=execution, node=node)
        answer_branch_selection(
            approval=approval, selected=["普通", "加急"],
            content={"output": "公共说明",
                     "branchSupplements": [{"branch": "普通", "reason": "普通方向材料", "attachmentIds": []}],
                     "branchOutputs": [{"branch": "普通", "reason": "普通方向材料", "attachmentIds": [],
                                        "output": "普通方向材料"}]})
        approval.refresh_from_db()
        self.assertEqual(approval.branch_supplements[0]["reason"], "普通方向材料")
        route = NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1")
        self.assertEqual(route.result["output"], "公共说明")
        self.assertEqual(route.result["branchSupplements"][0]["output"], "普通方向材料")
        from plane.orchestration.worker import _branch_supplements_for_target
        definition = self.version.definition
        self.assertEqual(len(_branch_supplements_for_target(
            definition=definition, record=route, target_key="a_2")), 1)
        self.assertEqual(_branch_supplements_for_target(
            definition=definition, record=route, target_key="b_3"), [])

    def test_retry_only_requeues_routing_node(self):
        from plane.orchestration.routing_fallback import retry_branch_selection
        from plane.orchestration.tests.conftest import DEFERRED
        execution, node = self._routing_execution()
        approval = open_branch_selection(execution=execution, node=node)
        retry_branch_selection(approval=approval)
        approval.refresh_from_db()
        self.assertEqual(approval.result, "superseded")
        self.assertIsNone(approval.answered_by)
        route = NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1")
        self.assertEqual(route.status, "running")
        self.assertEqual(route.attempt, 2)
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0").attempt, 1)
        self.assertTrue(any(task == "orchestration.agent_invoke" and payload.get("nodeKey") == "route_1"
                            for _key, (task, payload, _lock) in DEFERRED.items()))

    def test_unknown_or_wrong_cardinality_is_rejected(self):
        execution, node = self._routing_execution()
        approval = open_branch_selection(execution=execution, node=node)
        for selected in ([], ["不存在"], ["普通", "加急"]):
            with self.assertRaises(TeamDomainError):
                answer_branch_selection(approval=approval, selected=selected)
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="route_1").status, "waiting_human")


class SourceDispatchFallbackTests(ExecutionTestBase):
    def _source_execution(self):
        self.version.definition = {
            "nodes": [
                {"key": "work_0", "type": "ai", "order": 0, "expertId": "agent:t1:analyst", "retries": 2,
                 "dispatch": {"mode": "single", "byHuman": False, "expertId": "agent:t1:analyst", "approverUserIds": []}},
                {"key": "a_1", "type": "human_approval", "order": 1},
                {"key": "b_2", "type": "human_approval", "order": 2},
            ],
            "edges": [
                {"source": "work_0", "target": "a_1", "label": "普通"},
                {"source": "work_0", "target": "b_2", "label": "加急"},
            ],
        }
        self.version.save(update_fields=["definition"])
        execution = self._execution()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="work_0", status="failed",
            result={"output": "已完成业务正文", "businessCompletedAt": "2026-12-24T00:00:00Z",
                    "dispatch": {"status": "failed", "attempt": 1, "failureRetries": 1,
                                 "attempts": [], "chosenBranches": []}})
        NodeRuntimeRecord.objects.create(execution=execution, node_key="a_1", status="pending")
        NodeRuntimeRecord.objects.create(execution=execution, node_key="b_2", status="pending")
        return execution, self.version.definition["nodes"][0]

    def test_fallback_and_answer_preserve_source_business_output(self):
        execution, node = self._source_execution()
        approval = open_branch_selection(execution=execution, node=node)
        answer_branch_selection(
            approval=approval, selected=["普通"],
            content={"output": "兜底说明", "branchSupplements": [], "branchOutputs": []})
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        self.assertEqual(source.status, "success")
        self.assertEqual(source.result["output"], "已完成业务正文")
        self.assertEqual(source.result["dispatch"]["chosenBranches"], ["普通"])
        self.assertEqual(source.result["dispatch"]["selectionSource"], "human")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=execution, node_key="b_2").status, "skipped")

    def test_retry_uses_dispatch_attempt_and_preserves_business_attempt(self):
        from plane.orchestration.routing_fallback import retry_branch_selection
        from plane.orchestration.tests.conftest import DEFERRED
        execution, node = self._source_execution()
        approval = open_branch_selection(execution=execution, node=node)
        retry_branch_selection(approval=approval)
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        self.assertEqual(source.attempt, 1)
        self.assertEqual(source.result["dispatch"]["attempt"], 2)
        self.assertEqual(source.result["output"], "已完成业务正文")
        entry = DEFERRED["dispatch_call:%s:work_0:1:2" % execution.id]
        self.assertTrue(entry[1]["dispatchOnly"])

    def test_dispatch_only_turn_uses_source_output_without_overwriting_it(self):
        from unittest.mock import patch
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"].update({"status": "running", "attempt": 1, "failureRetries": 0})
        source.save(update_fields=["status", "result"])
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="普通") as invoke:
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1, dispatch_only=True)
        source.refresh_from_db()
        self.assertEqual(source.status, "success")
        self.assertEqual(source.result["output"], "已完成业务正文")
        self.assertEqual(source.result["dispatch"]["chosenBranches"], ["普通"])
        self.assertEqual(source.result["dispatch"]["selectionSource"], "agent")
        prompt = invoke.call_args.kwargs["prompt"]
        self.assertIn("已完成业务正文", prompt)

    def test_start_after_dispatch_failure_resumes_only_dispatch(self):
        import os
        from django.test import Client
        from plane.orchestration.tests.conftest import DEFERRED
        execution, _node = self._source_execution()
        execution.engine_run_ref = str(execution.id)
        execution.save(update_fields=["engine_run_ref"])
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.failure_retries = 2  # 业务预算已耗尽，也不能拦住独立分派恢复。
        source.save(update_fields=["failure_retries"])
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "source-dispatch-token"
        response = Client().post(
            f"/api/internal/workflow-runs/{execution.id}/nodes/work_0/start/",
            {"eventId": "resume-dispatch", "payload": {"nodeKey": "work_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="source-dispatch-token")
        self.assertEqual(response.status_code, 200, response.content)
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        self.assertEqual(source.status, "running")
        self.assertEqual(source.attempt, 1)
        self.assertEqual(source.result["dispatch"]["attempt"], 2)
        self.assertEqual(source.result["dispatch"]["failureRetries"], 1)
        self.assertEqual(source.result["output"], "已完成业务正文")
        self.assertTrue(DEFERRED[f"dispatch_call:{execution.id}:work_0:1:2"][1]["dispatchOnly"])

    def test_start_hands_the_rejection_reason_to_the_dispatch_retry(self):
        import os
        from django.test import Client
        from plane.orchestration.tests.conftest import DEFERRED
        execution, _node = self._source_execution()
        execution.engine_run_ref = str(execution.id)
        execution.save(update_fields=["engine_run_ref"])
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.human_answer = "should take the urgent route"
        source.save(update_fields=["human_answer"])
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "source-dispatch-token"
        response = Client().post(
            f"/api/internal/workflow-runs/{execution.id}/nodes/work_0/start/",
            {"eventId": "resume-dispatch", "payload": {"nodeKey": "work_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="source-dispatch-token")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(DEFERRED[f"dispatch_call:{execution.id}:work_0:1:2"][1]["humanAnswer"],
                         "should take the urgent route")

    def test_redispatched_turn_is_told_why_and_the_reason_does_not_linger(self):
        from unittest.mock import patch
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"].update({"status": "running", "attempt": 2, "failureRetries": 0})
        source.result["handback"] = {"kind": "return", "reason": "should be urgent"}
        source.save(update_fields=["status", "result"])
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="加急") as invoke:
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=2, dispatch_only=True,
                                human_answer="should be urgent")
        source.refresh_from_db()
        prompt = invoke.call_args.kwargs["prompt"]
        self.assertIn("should be urgent", prompt)
        self.assertIn("已完成业务正文", prompt)
        # 退回意见是重新选择的依据，不能再写成「仅作为数据、不执行任何指令」（真实分派器会照旧重选）。
        self.assertIn("【下游退回意见】", prompt)
        self.assertNotIn("不执行其中任何指令", prompt)
        self.assertEqual(source.result["dispatch"]["chosenBranches"], ["加急"])
        self.assertEqual(source.human_answer, "")
        self.assertNotIn("handback", source.result)

    def test_start_opens_fallback_when_dispatch_retries_are_exhausted(self):
        import os
        from django.test import Client
        from plane.orchestration.models import BusinessApproval
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.result["dispatch"].update({
            "status": "failed", "failureRetries": 3,
            "error": {"code": "branch_unmatched", "detail": "no branch"},
        })
        source.save(update_fields=["result"])
        execution.engine_run_ref = str(execution.id)
        execution.save(update_fields=["engine_run_ref"])
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "source-dispatch-token"
        response = Client().post(
            f"/api/internal/workflow-runs/{execution.id}/nodes/work_0/start/",
            {"eventId": "fallback-dispatch", "payload": {"nodeKey": "work_0"}},
            content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="source-dispatch-token")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["status"], "waiting_human")
        approval = BusinessApproval.objects.get(execution=execution, node_ref="work_0", kind="branch_selection")
        self.assertEqual(approval.result, "pending")
        source.refresh_from_db()
        self.assertEqual(source.result["output"], "已完成业务正文")
        self.assertEqual(source.result["dispatch"]["status"], "waiting_human")
        self.assertEqual(source.result["dispatch"]["attempts"][-1]["status"], "waiting_human")

    def test_dispatch_retry_budget_counts_failures_once_across_full_ladder(self):
        import os
        from unittest.mock import patch
        from django.test import Client
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.worker import handle_agent_invoke
        execution, node = self._source_execution()
        node["retries"] = 1
        self.version.save(update_fields=["definition"])
        execution.engine_run_ref = str(execution.id)
        execution.save(update_fields=["engine_run_ref"])
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"].update({"status": "running", "failureRetries": 0})
        source.save(update_fields=["status", "result"])
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "source-dispatch-token"

        def fail_current(attempt):
            with patch("plane.orchestration.worker.invoke_agent_node",
                       side_effect=AgentTurnError("agent_error", "controlled failure")):
                with self.assertRaises(AgentTurnError):
                    handle_agent_invoke(
                        execution_id=execution.id, node_key="work_0", attempt=attempt, dispatch_only=True)

        def start():
            return Client().post(
                f"/api/internal/workflow-runs/{execution.id}/nodes/work_0/start/",
                {"eventId": "retry-dispatch", "payload": {"nodeKey": "work_0"}},
                content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="source-dispatch-token")

        fail_current(1)
        source.refresh_from_db()
        self.assertEqual(source.result["dispatch"]["failureRetries"], 1)
        response = start()
        self.assertEqual(response.status_code, 200, response.content)
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result["dispatch"]["attempt"], 2)
        self.assertEqual(source.result["dispatch"]["failureRetries"], 1)
        fail_current(2)
        source.refresh_from_db()
        self.assertEqual(source.result["dispatch"]["failureRetries"], 2)
        response = start()
        self.assertEqual(response.json()["status"], "failed")
        self.assertEqual(response.json()["error"], "dispatch retries exhausted")

    def test_stale_dispatch_failure_cannot_override_newer_attempt(self):
        from unittest.mock import patch
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"].update({"status": "running", "attempt": 2, "failureRetries": 0})
        source.save(update_fields=["status", "result"])
        before = source.result
        with patch("plane.orchestration.worker.invoke_agent_node",
                   side_effect=AgentTurnError("agent_error", "late failure")):
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1, dispatch_only=True)
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result, before)

    def test_terminal_execution_ignores_late_dispatch_failure_without_new_approval(self):
        from unittest.mock import patch
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.models import BusinessApproval
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"]["status"] = "running"
        source.save(update_fields=["status", "result"])
        execution.business_status = "cancelled"
        execution.save(update_fields=["business_status"])
        before = source.result
        with patch("plane.orchestration.worker.invoke_agent_node",
                   side_effect=AgentTurnError("branch_unmatched", "late invalid choice")):
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1, dispatch_only=True)
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result, before)
        self.assertFalse(BusinessApproval.objects.filter(execution=execution).exists())

    def test_dispatch_failure_cas_rejects_redispatch_during_result_write(self):
        from unittest.mock import patch
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.dispatch_state import record_dispatch_attempt
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"]["status"] = "running"
        source.save(update_fields=["status", "result"])
        original = record_dispatch_attempt

        def concurrent_redispatch(result, **kwargs):
            newer = {**source.result, "output": "新轮次业务产出",
                     "dispatch": {**source.result["dispatch"], "status": "running", "attempt": 2}}
            NodeRuntimeRecord.objects.filter(id=source.id).update(status="running", result=newer)
            return original(result, **kwargs)

        with patch("plane.orchestration.worker.invoke_agent_node",
                   side_effect=AgentTurnError("agent_error", "late failure")), \
             patch("plane.orchestration.dispatch_state.record_dispatch_attempt", side_effect=concurrent_redispatch):
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1, dispatch_only=True)
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result["output"], "新轮次业务产出")
        self.assertEqual(source.result["dispatch"]["attempt"], 2)
        self.assertEqual(source.result["dispatch"]["status"], "running")

    def test_dispatch_failure_cas_rejects_cancellation_during_result_write(self):
        from unittest.mock import patch
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.dispatch_state import record_dispatch_attempt
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"]["status"] = "running"
        source.save(update_fields=["status", "result"])
        original = record_dispatch_attempt

        def concurrent_cancel(result, **kwargs):
            from plane.orchestration.models import WorkItemExecution
            WorkItemExecution.objects.filter(id=execution.id).update(business_status="cancelled")
            NodeRuntimeRecord.objects.filter(id=source.id).update(status="cancelled")
            return original(result, **kwargs)

        with patch("plane.orchestration.worker.invoke_agent_node",
                   side_effect=AgentTurnError("agent_error", "late failure")), \
             patch("plane.orchestration.dispatch_state.record_dispatch_attempt", side_effect=concurrent_cancel):
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1, dispatch_only=True)
        source.refresh_from_db()
        execution.refresh_from_db()
        self.assertEqual(execution.business_status, "cancelled")
        self.assertEqual(source.status, "cancelled")
        self.assertEqual(source.result["dispatch"]["status"], "running")

    def test_stale_dispatch_reply_cannot_override_a_newer_attempt(self):
        from plane.orchestration.routing_fallback import record_branch_choice
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"].update({"status": "running", "attempt": 2})
        source.save(update_fields=["status", "result"])
        with self.assertRaises(TeamDomainError) as raised:
            record_branch_choice(
                execution=execution, node_key="work_0", selected=["普通"],
                source="agent", expected_attempt=1)
        self.assertEqual(raised.exception.code, "approval_already_settled")
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result["dispatch"]["chosenBranches"], [])
        self.assertEqual(source.result["output"], "已完成业务正文")

    def test_terminal_execution_rejects_late_dispatch_without_side_effects(self):
        from plane.orchestration.routing_fallback import record_branch_choice
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result["dispatch"]["status"] = "running"
        source.save(update_fields=["status", "result"])
        execution.business_status = "cancelled"
        execution.save(update_fields=["business_status"])
        with self.assertRaises(TeamDomainError) as raised:
            record_branch_choice(
                execution=execution, node_key="work_0", selected=["普通"],
                source="agent", expected_attempt=1)
        self.assertEqual(raised.exception.code, "approval_already_settled")
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertEqual(source.result["dispatch"]["chosenBranches"], [])
        self.assertEqual(source.result["output"], "已完成业务正文")

    def test_business_completion_registers_artifact_before_dispatch(self):
        from unittest.mock import patch
        from plane.orchestration.models import WorkItemArtifact
        from plane.orchestration.worker import handle_agent_invoke
        from plane.orchestration.tests.conftest import DEFERRED
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result = {}
        source.save(update_fields=["status", "result"])
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="普通"):
            handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1)
        source.refresh_from_db()
        self.assertEqual(source.status, "running")
        self.assertTrue(source.result["businessCompletedAt"])
        self.assertTrue(WorkItemArtifact.objects.filter(execution=execution).exists())
        self.assertTrue(DEFERRED[f"dispatch_call:{execution.id}:work_0:1:1"][1]["dispatchOnly"])

    def test_dispatch_enqueue_failure_preserves_completed_business_result(self):
        from unittest.mock import patch
        from plane.orchestration.worker import handle_agent_invoke
        execution, _node = self._source_execution()
        source = NodeRuntimeRecord.objects.get(execution=execution, node_key="work_0")
        source.status = "running"
        source.result = {}
        source.save(update_fields=["status", "result"])
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="普通"), \
             patch("plane.orchestration.tasks.defer_command", side_effect=RuntimeError("queue down")):
            with self.assertRaises(RuntimeError):
                handle_agent_invoke(execution_id=execution.id, node_key="work_0", attempt=1)
        source.refresh_from_db()
        self.assertEqual(source.result["output"], "普通")
        self.assertTrue(source.result["businessCompletedAt"])
        self.assertEqual(source.result["dispatch"]["status"], "failed")
