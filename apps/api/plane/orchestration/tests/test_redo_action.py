# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""重新生成内容与重新分派的动作语义。"""
from django.test import SimpleTestCase

from plane.orchestration.execution import on_engine_started, on_human_redo
from plane.orchestration.models import NodeRuntimeRecord, WorkItemExecution
from plane.orchestration.redo_action import suggest_redo_action
from plane.orchestration.services import TeamDomainError
from plane.orchestration.tests.test_execution_events import ExecutionTestBase


class RedoActionTests(ExecutionTestBase):
    def _execution(self):
        self.version.definition = {
            "nodes": [
                {"key": "work_0", "type": "ai", "order": 0},
                {"key": "route_1", "type": "condition", "order": 1},
                {"key": "confirm_2", "type": "human_approval", "order": 2},
            ],
            "edges": [
                {"source": "work_0", "target": "route_1"},
                {"source": "route_1", "target": "confirm_2"},
            ],
        }
        self.version.save(update_fields=["definition"])
        ex = WorkItemExecution.objects.create(issue=self.issue, binding=self.binding)
        on_engine_started(execution_id=ex.id, event_id="start", engine_run_ref="redo-action-run")
        for key in ("work_0", "route_1"):
            NodeRuntimeRecord.objects.create(execution=ex, node_key=key, status="success")
        NodeRuntimeRecord.objects.create(execution=ex, node_key="confirm_2", status="waiting_human")
        return ex

    def test_redo_content_skips_condition_and_targets_business_node(self):
        ex = self._execution()
        _, target_def = on_human_redo(
            execution_id=ex.id, node_ref="confirm_2", feedback="content wrong",
            event_id="reject-content", redo_action="redo_content")
        operation = ex.reruns.get()
        self.assertEqual(target_def["key"], "work_0")
        self.assertEqual(set(operation.affected_node_keys), {"work_0", "route_1", "confirm_2"})

    def test_redispatch_only_reruns_condition(self):
        ex = self._execution()
        _, target_def = on_human_redo(
            execution_id=ex.id, node_ref="confirm_2", feedback="wrong route",
            event_id="reject-route", redo_action="redispatch")
        operation = ex.reruns.get()
        self.assertEqual(target_def["key"], "route_1")
        self.assertEqual(set(operation.affected_node_keys), {"route_1", "confirm_2"})

    def test_redispatch_source_preserves_business_output(self):
        ex = self._execution()
        self.version.definition = {
            "nodes": [
                {"key": "work_0", "type": "ai", "order": 0,
                 "dispatch": {"mode": "single", "byHuman": False}},
                {"key": "confirm_2", "type": "human_approval", "order": 2},
            ],
            "edges": [{"source": "work_0", "target": "confirm_2", "label": "下一项"}],
        }
        self.version.save(update_fields=["definition"])
        work = NodeRuntimeRecord.objects.get(execution=ex, node_key="work_0")
        work.result = {"output": "保留业务正文", "businessCompletedAt": "2026-12-24T00:00:00Z",
                       "dispatch": {"status": "success", "attempt": 1, "failureRetries": 0,
                                    "attempts": [], "chosenBranches": ["下一项"]}}
        work.save(update_fields=["result"])
        _, target = on_human_redo(
            execution_id=ex.id, node_ref="confirm_2", feedback="wrong route",
            event_id="reject-source-route", redo_action="redispatch")
        self.assertEqual(target["key"], "work_0")
        work.refresh_from_db()
        self.assertEqual(work.result["output"], "保留业务正文")
        self.assertTrue(work.result["businessCompletedAt"])
        self.assertEqual(work.result["dispatch"]["status"], "pending")
        self.assertEqual(work.result["dispatch"]["attempt"], 2)
        self.assertEqual(work.result["dispatch"]["chosenBranches"], [])
        operation = ex.reruns.get()
        self.assertEqual(operation.kind, "redispatch")

    def test_redispatch_tool_source_preserves_tool_output(self):
        ex = self._execution()
        self.version.definition = {
            "nodes": [
                {"key": "fetch_0", "type": "tool", "order": 0, "toolName": "zentao.list_bugs",
                 "dispatch": {"mode": "single", "byHuman": False, "expertId": "agent:t1:analyst"}},
                {"key": "confirm_2", "type": "human_approval", "order": 2},
            ],
            "edges": [{"source": "fetch_0", "target": "confirm_2", "label": "下一项"}],
        }
        self.version.save(update_fields=["definition"])
        work = NodeRuntimeRecord.objects.get(execution=ex, node_key="work_0")
        work.node_key = "fetch_0"
        work.result = {"output": "工具业务产出", "businessCompletedAt": "2026-12-24T00:00:00Z",
                       "dispatch": {"status": "success", "attempt": 1, "failureRetries": 0,
                                    "attempts": [], "chosenBranches": ["下一项"]}}
        work.save(update_fields=["node_key", "result"])
        _, target = on_human_redo(
            execution_id=ex.id, node_ref="confirm_2", feedback="wrong route",
            event_id="reject-tool-route", redo_action="redispatch")
        self.assertEqual(target["key"], "fetch_0")
        work.refresh_from_db()
        self.assertEqual(work.result["output"], "工具业务产出")
        self.assertEqual(work.result["dispatch"]["status"], "pending")
        self.assertEqual(work.result["dispatch"]["attempt"], 2)
        self.assertEqual(ex.reruns.get().kind, "redispatch")

    def test_redo_content_without_business_upstream_fails_loudly(self):
        ex = self._execution()
        self.version.definition = {
            "nodes": [{"key": "route_1", "type": "condition"},
                      {"key": "confirm_2", "type": "human_approval"}],
            "edges": [{"source": "route_1", "target": "confirm_2"}],
        }
        self.version.save(update_fields=["definition"])
        with self.assertRaises(TeamDomainError) as caught:
            on_human_redo(execution_id=ex.id, node_ref="confirm_2", feedback="content",
                          event_id="reject-no-content", redo_action="redo_content")
        self.assertEqual(caught.exception.code, "redo_no_upstream")


class RedoActionSuggestionTests(SimpleTestCase):
    def test_suggestion_only_when_text_is_clear(self):
        self.assertEqual(suggest_redo_action("分派路径选错了"), "redispatch")
        self.assertEqual(suggest_redo_action("金额错误，请重新生成"), "redo_content")
        self.assertIsNone(suggest_redo_action("单据有问题"))
        self.assertIsNone(suggest_redo_action(""))
