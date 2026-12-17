# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""read_attachment 端点测试（attachment v2 §2.3）：票据鉴权 + 归属校验
（fail-closed）+ 解析分段 + 语义化错误面。

依赖 AgentAskTestBase 画布基建造执行；附件用 ContentFile 落 default_storage
（测试环境为本地 FileField 存储，document-parsing 对 txt/docx 均可解析）。
"""

import uuid

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test import override_settings

from .test_agent_ask import AgentAskTestBase


@override_settings()
class AttachmentReadTests(AgentAskTestBase):
    def setUp(self):
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "steer-token"
        self.ex = self._running_execution()
        self.client.defaults["HTTP_X_ORCHESTRATION_TOKEN"] = "steer-token"

    def _upload(self, name: str, content: bytes):
        from plane.db.models import FileAsset
        stored = default_storage.save(f"test-assets/{uuid.uuid4()}/{name}", ContentFile(content))
        return FileAsset.objects.create(
            workspace_id=self.ex.issue.project.workspace_id,
            project_id=self.ex.issue.project_id,
            issue=self.ex.issue,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
            attributes={"name": name},
            asset=stored, size=len(content), is_uploaded=True,
        )

    def _issue_grant(self):
        from plane.orchestration.worker import _issue_tool_grant
        return _issue_tool_grant(str(self.ex.id), "analyze_0")

    def _get(self, asset_id: str, ticket: str, offset: int | None = None, token: str | None = "steer-token"):
        q = f"?ticket={ticket}" + (f"&offset={offset}" if offset is not None else "")
        return self.client.get(
            f"/api/internal/platform-tools/attachments/{asset_id}/{q}".replace("//", "/"),
            headers={} if token is None else {"HTTP_X_ORCHESTRATION_TOKEN": token},
        )

    def test_read_text_attachment(self):
        asset = self._upload("说明.txt", "货主：红豆杉；毛重：480 KGM".encode())
        r = self._get(str(asset.id), self._issue_grant())
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(data["filename"], "说明.txt")
        self.assertIn("480 KGM", data["text"])
        self.assertFalse(data["truncated"])
        self.assertIsNone(data["next_offset"])

    def test_segmentation(self):
        asset = self._upload("长文.txt", ("甲" * 60_000).encode())
        r = self._get(str(asset.id), self._issue_grant())
        data = r.json()
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["text"]), 50_000)
        self.assertEqual(data["next_offset"], 50_000)
        r2 = self._get(str(asset.id), self._issue_grant(), offset=50_000)
        data2 = r2.json()
        self.assertFalse(data2["truncated"])
        self.assertEqual(data2["offset"], 50_000)

    def test_cross_issue_asset_404_same_copy(self):
        # 跨卡文件 → 404（与不存在同一文案防枚举）
        from plane.db.models import FileAsset
        asset = self._upload("别卡.txt", "别家数据".encode())
        FileAsset.objects.filter(id=asset.id).update(issue=None)
        r = self._get(str(asset.id), self._issue_grant())
        self.assertEqual(r.status_code, 404)
        self.assertIn("原样复制", r.json()["message"])

    def test_missing_asset_404(self):
        r = self._get(str(uuid.uuid4()), self._issue_grant())
        self.assertEqual(r.status_code, 404)

    def test_agent_output_is_limited_to_current_execution_ancestors(self):
        asset = self._upload("上游产出.txt", "完整上游内容".encode())
        asset.attributes.update({
            "agent_generated": True, "execution_id": str(self.ex.id), "node_key": "upstream_0",
        })
        asset.save(update_fields=["attributes"])
        definition = self.ex.binding.workflow_version.definition
        definition["nodes"].append({"key": "upstream_0", "type": "ai"})
        definition["nodes"].append({"key": "parallel_1", "type": "ai"})
        definition["edges"].append({"source": "upstream_0", "target": "analyze_0"})
        self.ex.binding.workflow_version.definition = definition
        self.ex.binding.workflow_version.save(update_fields=["definition"])
        self.assertEqual(self._get(str(asset.id), self._issue_grant()).status_code, 200)

        asset.attributes["node_key"] = "parallel_1"
        asset.save(update_fields=["attributes"])
        self.assertEqual(self._get(str(asset.id), self._issue_grant()).status_code, 404)

        asset.attributes["node_key"] = "upstream_0"
        asset.attributes["execution_id"] = str(uuid.uuid4())
        asset.save(update_fields=["attributes"])
        self.assertEqual(self._get(str(asset.id), self._issue_grant()).status_code, 404)

    def test_bad_ticket_403(self):
        asset = self._upload("说明.txt", "x".encode())
        r = self._get(str(asset.id), "expired-ticket")
        self.assertEqual(r.status_code, 403)

    def test_missing_token_401(self):
        asset = self._upload("说明.txt", "x".encode())
        del self.client.defaults["HTTP_X_ORCHESTRATION_TOKEN"]
        r = self._get(str(asset.id), self._issue_grant(), token=None)
        self.assertEqual(r.status_code, 401)
