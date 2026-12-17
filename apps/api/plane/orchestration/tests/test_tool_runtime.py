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

    def test_catalog_lists_registered_tools(self):
        from plane.orchestration.tool_registry import list_tool_catalog
        names = {entry["tool_name"] for entry in list_tool_catalog()}
        self.assertIn("zentao.list_bugs", names)
        self.assertIn("zentao.session_check", names)
