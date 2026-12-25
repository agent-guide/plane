# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from types import SimpleNamespace

from django.test import SimpleTestCase

from plane.orchestration.dispatch_preview import build_dispatch_preview
from plane.orchestration.tests.test_execution_events import ExecutionTestBase

GRAPH = {
    "version": 1,
    "nodes": [{"id": "start", "type": "human_confirm", "data": {"name": "start"}},
              {"id": "a", "type": "human_confirm", "data": {"name": "A"}},
              {"id": "b", "type": "human_confirm", "data": {"name": "B"}}],
    "edges": [{"source": "start", "target": "a", "label": "A", "dispatch": {"mode": "single"}},
              {"source": "start", "target": "b", "label": "B", "dispatch": {"mode": "single"}}],
}


class DispatchPreviewTests(SimpleTestCase):
    def test_sample_preview_is_explicit_about_missing_runtime_inputs(self):
        result = build_dispatch_preview(workflow=SimpleNamespace(draft=GRAPH), node_id="start", sample="样例结论")
        self.assertFalse(result["usesRealExecution"])
        self.assertIn("样例结论", result["prompt"])
        self.assertIn("task_title", result["missing"])
        self.assertEqual(result["legalOutput"]["allowedLabels"], ["A", "B"])
        self.assertFalse(result["legalOutput"]["emptyAllowed"])
    def test_preview_does_not_match_source_with_same_id_prefix(self):
        graph = {
            "version": 1,
            "nodes": [
                {"id": "work", "type": "human_confirm", "data": {"name": "work"}},
                {"id": "work_retry", "type": "human_confirm", "data": {"name": "work retry"}},
                *[{"id": key, "type": "human_confirm", "data": {"name": key.upper()}}
                  for key in ("a", "b", "c", "d")],
            ],
            "edges": [
                {"source": "work", "target": "a", "label": "A", "dispatch": {"mode": "single"}},
                {"source": "work", "target": "b", "label": "B", "dispatch": {"mode": "single"}},
                {"source": "a", "target": "work_retry"},
                {"source": "work_retry", "target": "c", "label": "C", "dispatch": {"mode": "single"}},
                {"source": "work_retry", "target": "d", "label": "D", "dispatch": {"mode": "single"}},
            ],
        }
        result = build_dispatch_preview(
            workflow=SimpleNamespace(draft=graph), node_id="work", sample="源节点结论")
        self.assertEqual(result["legalOutput"]["allowedLabels"], ["A", "B"])


class RealDispatchPreviewTests(ExecutionTestBase):
    def test_real_execution_supplies_task_and_upstream_file_references(self):
        ex = self._execution()
        self.version.definition = {
            "nodes": [{"key": "work_0", "type": "ai", "order": 0},
                      {"key": "dispatch_start_1", "type": "condition", "order": 1},
                      {"key": "a_2", "type": "human_approval", "order": 2},
                      {"key": "b_3", "type": "human_approval", "order": 3}],
            "edges": [{"source": "work_0", "target": "dispatch_start_1"},
                      {"source": "dispatch_start_1", "target": "a_2", "label": "A"},
                      {"source": "dispatch_start_1", "target": "b_3", "label": "B"}],
        }
        self.version.save(update_fields=["definition"])
        from plane.orchestration.models import NodeRuntimeRecord
        NodeRuntimeRecord.objects.create(execution=ex, node_key="work_0", status="success", result={
            "output": "完整结论", "artifacts": [{"file_id": "real-file", "name": "完整产出.txt"}],
        })
        result = build_dispatch_preview(workflow=SimpleNamespace(draft={}), node_id="start", execution=ex)
        self.assertTrue(result["usesRealExecution"])
        self.assertEqual(result["task"]["title"], ex.issue.name)
        self.assertEqual(result["files"][0]["file_id"], "real-file")
        self.assertIn("完整结论", result["prompt"])
        self.assertNotIn("upstream_output", result["missing"])
