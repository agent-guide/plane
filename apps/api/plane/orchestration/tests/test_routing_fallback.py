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
