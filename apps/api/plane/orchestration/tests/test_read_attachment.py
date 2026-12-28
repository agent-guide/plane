# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""read_attachment：内部密钥 + file_id，不做附件资源级归属鉴权。

新版走 POST JSON；旧 GET 在工具升级期间保留并忽略 ticket。解析、存储和
文本分段共用同一实现。测试环境用本地 FileField 存储。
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

    def _upload(self, name: str, content: bytes, **fields):
        from plane.db.models import FileAsset
        stored = default_storage.save(f"test-assets/{uuid.uuid4()}/{name}", ContentFile(content))
        return FileAsset.objects.create(
            workspace_id=self.ex.issue.project.workspace_id,
            project_id=self.ex.issue.project_id,
            issue=self.ex.issue,
            entity_type=FileAsset.EntityTypeContext.ISSUE_ATTACHMENT,
            attributes={"name": name},
            asset=stored, size=len(content), is_uploaded=True,
            **fields,
        )

    def _get(self, asset_id: str, ticket: str = "legacy-ticket", offset: int | None = None):
        q = f"?ticket={ticket}"
        if offset is not None:
            q += f"&offset={offset}"
        return self.client.get(f"/api/internal/platform-tools/attachments/{asset_id}/{q}")

    def _post(self, asset_id: str = "", offset: int | None = None):
        payload = {"file_id": asset_id}
        if offset is not None:
            payload["offset"] = offset
        return self.client.post(
            "/api/internal/platform-tools/attachments/read/", payload,
            content_type="application/json")

    def test_read_text_attachment_by_file_id_only(self):
        asset = self._upload("说明.txt", "货主：红豆杉；毛重：480 KGM".encode())
        r = self._post(str(asset.id))
        self.assertEqual(r.status_code, 200, r.content)
        data = r.json()
        self.assertEqual(data["filename"], "说明.txt")
        self.assertIn("480 KGM", data["text"])
        self.assertFalse(data["truncated"])
        self.assertIsNone(data["next_offset"])

    def test_legacy_get_ignores_valid_or_invalid_ticket(self):
        asset = self._upload("旧工具.txt", b"legacy-compatible")
        for ticket in ("", "expired-ticket", "guessed-by-chat-agent"):
            with self.subTest(ticket=ticket):
                r = self._get(str(asset.id), ticket=ticket)
                self.assertEqual(r.status_code, 200, r.content)
                self.assertEqual(r.json()["text"], "legacy-compatible")

    def test_segmentation(self):
        asset = self._upload("长文.txt", ("甲" * 60_000).encode())
        r = self._post(str(asset.id))
        data = r.json()
        self.assertTrue(data["truncated"])
        self.assertEqual(len(data["text"]), 50_000)
        self.assertEqual(data["next_offset"], 50_000)
        r2 = self._post(str(asset.id), offset=50_000)
        data2 = r2.json()
        self.assertFalse(data2["truncated"])
        self.assertEqual(data2["offset"], 50_000)
        self.assertEqual(data2["text"], "甲" * 10_000)

    def test_unbound_cross_card_comment_and_workspace_assets_are_readable(self):
        unbound = self._upload("无工作项.txt", "独立附件".encode())
        unbound.issue = None
        unbound.project = None
        unbound.save(update_fields=["issue", "project"])

        from plane.db.models import Issue, IssueComment, Workspace
        other_card = self._upload("其他工作项.txt", "跨工作项可读".encode())
        other_card.issue = Issue.objects.create(
            project=self.project, name="另一工作项", created_by=self.owner)
        other_card.save(update_fields=["issue"])

        comment = IssueComment.objects.create(
            project=self.project, workspace=self.ws, issue=self.issue,
            actor=self.owner, created_by=self.owner, comment_html="<p>评论附件</p>")
        comment_asset = self._upload("评论附件.txt", "评论附件可读".encode())
        comment_asset.issue = None
        comment_asset.comment = comment
        comment_asset.save(update_fields=["issue", "comment"])

        other_workspace = Workspace.objects.create(
            name="other-ws", slug="other-ws", owner=self.owner)
        cross_workspace = self._upload("其他工作区.txt", "跨工作区可读".encode())
        cross_workspace.workspace = other_workspace
        cross_workspace.issue = None
        cross_workspace.project = None
        cross_workspace.save(update_fields=["workspace", "issue", "project"])

        cases = (
            (unbound, "独立附件"),
            (other_card, "跨工作项可读"),
            (comment_asset, "评论附件可读"),
            (cross_workspace, "跨工作区可读"),
        )
        for asset, expected in cases:
            with self.subTest(asset=asset.id):
                r = self._post(str(asset.id))
                self.assertEqual(r.status_code, 200, r.content)
                self.assertEqual(r.json()["text"], expected)

    def test_agent_output_from_any_execution_or_branch_is_readable(self):
        asset = self._upload("历史旁支产物.txt", "历史产物仍可读".encode())
        asset.attributes.update({
            "agent_generated": True,
            "execution_id": uuid.uuid4().hex,
            "node_key": "parallel_or_old_attempt",
        })
        asset.save(update_fields=["attributes"])
        self.ex.business_status = "completed"
        self.ex.save(update_fields=["business_status"])

        r = self._post(str(asset.id))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["text"], "历史产物仍可读")

    def test_missing_malformed_unuploaded_and_deleted_assets_return_same_404(self):
        deleted = self._upload("已删除.txt", b"deleted")
        deleted.is_deleted = True
        deleted.save(update_fields=["is_deleted"])
        unuploaded = self._upload("未上传.txt", b"pending")
        unuploaded.is_uploaded = False
        unuploaded.save(update_fields=["is_uploaded"])

        for asset_id in (str(uuid.uuid4()), "not-a-uuid", str(unuploaded.id), str(deleted.id)):
            with self.subTest(asset_id=asset_id):
                r = self._post(asset_id)
                self.assertEqual(r.status_code, 404, r.content)
                self.assertEqual(r.json()["error"], "not_found_or_unavailable")

    def test_missing_file_id_is_400(self):
        r = self._post()
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "file_id_required")

    def test_missing_internal_token_is_401(self):
        asset = self._upload("说明.txt", b"x")
        self.client.defaults.pop("HTTP_X_ORCHESTRATION_TOKEN", None)
        self.assertEqual(self._post(str(asset.id)).status_code, 401)
        self.assertEqual(self._get(str(asset.id), ticket="anything").status_code, 401)

    def test_legacy_xls_attachment_is_parsed(self):
        """Excel 97-2003 二进制表格（.xls）可读——回归：此前与 .xlsx 一并交给
        openpyxl，读不了并落到「存储异常」500。"""
        from pathlib import Path
        data = (Path(__file__).parent / "fixtures" / "attachment-legacy.xls").read_bytes()
        asset = self._upload("EBOI2025000023-客服部.xls", data)
        r = self._post(str(asset.id))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["filename"], "EBOI2025000023-客服部.xls")
        self.assertIn("工作表：客服部", body["text"])
        self.assertIn("一般贸易 | 2025-11-21 | 1250.5 | True", body["text"])

    def test_unparsable_attachment_is_415_naming_the_file(self):
        """解析失败返回 415 并带文件名。回归：错误分支自身抛过异常
        （日志调用漏传异常对象），把 415 变成了 500「存储异常」。"""
        asset = self._upload("坏表格.xlsx", b"not a real xlsx zip")
        with self.assertLogs("plane.exception", level="ERROR") as logs:
            r = self._post(str(asset.id))
        self.assertEqual(r.status_code, 415, r.content)
        body = r.json()
        self.assertEqual(body["error"], "unparsable_format")
        self.assertIn("《坏表格.xlsx》", body["message"])
        # 失败必须留痕：日志里是真实原因（解析库抛的异常），不是错误处理自身的异常
        self.assertIn("BadZipFile", "\n".join(logs.output))
        self.assertNotIn("TypeError", "\n".join(logs.output))

    def test_storage_failure_is_500_naming_the_file(self):
        """存储读不到返回 500 storage_error，提示带文件名，真实异常进日志。"""
        from unittest import mock

        asset = self._upload("说明.txt", b"x")
        # open 定义在存储基类 Storage 上（各后端继承），按基类打桩对任何后端成立
        with mock.patch("django.core.files.storage.Storage.open",
                        side_effect=OSError("storage unreachable")):
            with self.assertLogs("plane.exception", level="ERROR") as logs:
                r = self._post(str(asset.id))
        self.assertEqual(r.status_code, 500, r.content)
        body = r.json()
        self.assertEqual(body["error"], "storage_error")
        self.assertIn("《说明.txt》", body["message"])
        self.assertIn("storage unreachable", "\n".join(logs.output))
