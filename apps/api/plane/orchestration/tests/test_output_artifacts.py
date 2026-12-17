# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""统一大产物文件交接测试。"""
from django.core.files.storage import default_storage
from django.test import TestCase

from plane.db.models import FileAsset
from plane.orchestration.output_artifacts import persist_large_text_output
from plane.orchestration.tests.test_execution_events import ExecutionTestBase


class OutputArtifactTests(ExecutionTestBase):
    def test_large_output_is_full_file_and_deduplicated(self):
        ex = self._execution()
        self.version.definition["nodes"] = [{"key": "work_0", "type": "ai", "name": "长报告", "expertId": "agent:t:writer"}]
        self.version.save(update_fields=["definition"])
        text = "A" * 5000
        first = persist_large_text_output(execution=ex, node_key="work_0", text=text, attempt=1)
        second = persist_large_text_output(execution=ex, node_key="work_0", text=text, attempt=1)
        self.assertEqual(first[0]["execution_id"], str(ex.id))
        self.assertEqual(first[0]["node_key"], "work_0")
        self.assertEqual(first[0]["mime_type"], "text/plain")
        self.assertEqual(first[0]["producer_type"], "agent")
        self.assertTrue(first[0]["producer_id"])
        self.assertTrue(first[0]["created_at"])
        self.assertTrue(first[0]["name"].endswith("-完整产出.txt"))
        self.assertNotIn("work_0", first[0]["name"])
        self.assertEqual(first[0]["size"], 5000)
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["file_id"], second[0]["file_id"])
        asset = FileAsset.objects.get(id=first[0]["file_id"])
        self.assertTrue(asset.attributes["agent_generated"])
        self.assertTrue(asset.attributes["complete"])
        self.assertEqual(asset.attributes["content_hash"], first[0]["content_hash"])
        with default_storage.open(asset.asset.name, "rb") as handle:
            self.assertEqual(handle.read().decode(), text)

    def test_small_output_stays_inline(self):
        ex = self._execution()
        self.assertEqual(persist_large_text_output(execution=ex, node_key="work_0", text="short", attempt=1), [])
