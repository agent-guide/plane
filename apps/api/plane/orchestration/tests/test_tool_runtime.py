# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""确定性工具节点运行时契约。"""
from unittest.mock import patch

from plane.orchestration.execution import start_execution
from plane.orchestration.models import NodeRuntimeRecord
from plane.orchestration.tests.test_worker_endpoints import StartExecutionTestBase
from plane.orchestration.tool_runtime import handle_tool_invoke


class ToolRuntimeTests(StartExecutionTestBase):
    def _execution(self):
        self.version.definition = {
            "nodes": [{"key": "fetch_0", "type": "tool", "toolName": "zentao.list_bugs",
                       "connection": "shared-zentao", "params": {"limit": 2}}],
            "edges": [],
        }
        self.version.save(update_fields=["definition"])
        ex = start_execution(issue=self.issue, binding=self.binding, user_id=self.owner.id)
        NodeRuntimeRecord.objects.create(execution=ex, node_key="fetch_0")
        return ex

    def test_tool_runs_deterministically_with_server_resolved_connection(self):
        ex = self._execution()
        with patch("plane.orchestration.tool_runtime.run_tool", return_value='{"count":2}') as tool, \
             patch("plane.orchestration.connections.resolve_connection",
                   return_value={"url": "https://zentao.local"}) as resolve, \
             patch("plane.orchestration.worker._internal_node_call") as callback:
            handle_tool_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1)
        self.assertEqual(tool.call_args.args[1], {"url": "https://zentao.local"})
        self.assertEqual(tool.call_args.args[2], {"limit": 2})
        resolve.assert_called_once()
        result = callback.call_args.args[2]["result"]
        self.assertEqual(result["output"], '{"count":2}')
        self.assertNotIn("zentaosid", str(result))
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="fetch_0")
        self.assertIsNotNone(record.round_started_at)

    def test_tool_failure_uses_node_retry_budget(self):
        ex = self._execution()
        with patch("plane.orchestration.tool_runtime.run_tool", side_effect=ValueError("bad session")):
            with self.assertRaises(ValueError):
                handle_tool_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1)
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="fetch_0").status, "retrying")

    def _dispatch_execution(self):
        ex = self._execution()
        self.version.definition = {
            "nodes": [
                {"key": "fetch_0", "type": "tool", "toolName": "zentao.list_bugs",
                 "dispatch": {"mode": "single", "byHuman": False, "expertId": "agent:t1:analyst"}},
                {"key": "a_1", "type": "human_approval"},
                {"key": "b_2", "type": "human_approval"},
            ],
            "edges": [{"source": "fetch_0", "target": "a_1", "label": "A"},
                      {"source": "fetch_0", "target": "b_2", "label": "B"}],
        }
        self.version.save(update_fields=["definition"])
        return ex

    def test_tool_completion_defers_dispatch_without_finishing_source(self):
        ex = self._dispatch_execution()
        with patch("plane.orchestration.tool_runtime.run_tool", return_value='{"count":2}'), \
             patch("plane.orchestration.worker._internal_node_call") as callback, \
             patch("plane.orchestration.tasks.defer_command") as defer:
            handle_tool_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1)
        callback.assert_not_called()
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="fetch_0")
        self.assertEqual(record.status, "running")
        self.assertEqual(record.result["output"], '{"count":2}')
        self.assertTrue(record.result["businessCompletedAt"])
        self.assertTrue(defer.call_args.kwargs["payload"]["dispatchOnly"])

    def test_tool_dispatch_turn_uses_dispatch_agent_and_preserves_tool_output(self):
        from plane.orchestration.worker import handle_agent_invoke
        ex = self._dispatch_execution()
        with patch("plane.orchestration.tool_runtime.run_tool", return_value='{"count":2}'):
            handle_tool_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1)
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="A") as invoke:
            handle_agent_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1, dispatch_only=True)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="fetch_0")
        self.assertEqual(record.status, "success")
        self.assertEqual(record.result["output"], '{"count":2}')
        self.assertEqual(record.result["dispatch"]["chosenBranches"], ["A"])
        self.assertEqual(invoke.call_args.kwargs["agent_definition_id"], "agent:t1:analyst")
        self.assertIn('{"count":2}', invoke.call_args.kwargs["prompt"])

    def test_tool_dispatch_enqueue_failure_keeps_business_output(self):
        ex = self._dispatch_execution()
        with patch("plane.orchestration.tool_runtime.run_tool", return_value='{"count":2}'), \
             patch("plane.orchestration.tasks.defer_command", side_effect=RuntimeError("queue down")):
            with self.assertRaises(RuntimeError):
                handle_tool_invoke(execution_id=ex.id, node_key="fetch_0", attempt=1)
        record = NodeRuntimeRecord.objects.get(execution=ex, node_key="fetch_0")
        self.assertEqual(record.status, "failed")
        self.assertEqual(record.result["output"], '{"count":2}')
        self.assertTrue(record.result["businessCompletedAt"])
        self.assertEqual(record.result["dispatch"]["status"], "failed")
        self.assertEqual(record.result["error_normalized"]["code"], "gateway_unreachable")

    def test_catalog_lists_registered_tools(self):
        from plane.orchestration.tool_registry import list_tool_catalog
        names = {entry["tool_name"] for entry in list_tool_catalog()}
        self.assertIn("zentao.list_bugs", names)
        self.assertIn("zentao.session_check", names)
