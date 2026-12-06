# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""agent 产出文件上传（attachment-url-pipeline §三）：upload_file 工具 →
plane 内部端点 → FileAsset（agent_generated 元数据）——票据即归属、
fail-closed 过期拒、大小/类型白名单、同名追加序号、存储前缀 agent-output/。"""

import base64
import os
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.storage import InMemoryStorage
from django.test import TestCase, Client
from django.utils import timezone as dj_tz

from plane.db.models import FileAsset
from plane.db.models.workspace import Workspace
from plane.db.models.project import Project
from plane.db.models.issue import Issue
from plane.orchestration.models import (
    AgentTeam, PlatformToolGrant, ProjectTeamBinding, WorkflowDefinition,
    WorkItemExecution)
from plane.orchestration.worker import _issue_tool_grant

User = get_user_model()


class AgentUploadTests(TestCase):
    def setUp(self):
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "up-token"
        self.owner = User.objects.create_user(email="up@test.io", username="up")
        self.ws = Workspace.objects.create(name="up", slug="up-orch", owner=self.owner)
        self.project = Project.objects.create(
            name="upp", identifier="UPORCH", workspace=self.ws, created_by=self.owner)
        self.issue = Issue.objects.create(
            workspace=self.ws, project=self.project, name="上传测试卡", created_by=self.owner)
        wf = WorkflowDefinition.objects.create(project=self.project, name="上传流程")
        ver = wf.versions.create(
            version=1, status="published",
            definition={"nodes": [{"key": "n_gen", "name": "报关单生成", "type": "agent"}], "edges": []},
            published_at=dj_tz.now())
        team = AgentTeam.objects.create(workspace=self.ws, name="upt")
        binding = ProjectTeamBinding.objects.create(
            project=self.project, team=team, workflow_version=ver, status="active")
        self.execution = WorkItemExecution.objects.create(issue=self.issue, binding=binding)
        self.client = Client()
        # 本地 default_storage 指向无凭证 S3 替身——换内存存储测落盘语义
        self._storage_patch = patch(
            "django.core.files.storage.default_storage", InMemoryStorage())
        self._storage_patch.start()
        self.addCleanup(self._storage_patch.stop)

    def _post(self, payload, token="up-token"):
        return self.client.post(
            "/api/internal/platform-tools/uploads/", payload,
            content_type="application/json",
            HTTP_X_ORCHESTRATION_TOKEN=token)

    def _payload(self, content=b"col1,col2\n1,x\n", filename="report.csv", ticket=None):
        return {
            "content_base64": base64.b64encode(content).decode(),
            "filename": filename,
            "ticket": ticket or _issue_tool_grant(str(self.execution.id), "n_gen"),
        }

    def test_happy_path_creates_agent_file_asset(self):
        r = self._post(self._payload())
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["filename"], "report.csv")
        self.assertEqual(body["size"], 14)
        asset = FileAsset.objects.get(id=body["file_id"])
        self.assertTrue(asset.attributes["agent_generated"])
        self.assertEqual(asset.attributes["node_name"], "报关单生成")
        self.assertEqual(asset.issue, self.issue)
        self.assertEqual(asset.entity_type, FileAsset.EntityTypeContext.ISSUE_ATTACHMENT)
        self.assertTrue(asset.is_uploaded)
        # 存储前缀（§3.3）+ 登录态下载路径
        self.assertTrue(str(asset.asset.name).startswith(
            f"agent-output/{self.execution.id}/n_gen/"))
        self.assertIn(str(asset.id), body["download_path"])

    def test_auth_required(self):
        r = self._post(self._payload(), token="wrong")
        self.assertEqual(r.status_code, 401, r.content)

    def test_invalid_ticket_rejected(self):
        r = self._post(self._payload(ticket="deadbeefdead"))
        self.assertEqual(r.status_code, 403, r.content)

    def test_expired_ticket_rejected(self):
        ticket = _issue_tool_grant(str(self.execution.id), "n_gen")
        PlatformToolGrant.objects.filter(ticket=ticket).update(
            expires_at=dj_tz.now() - timedelta(seconds=1))
        r = self._post(self._payload(ticket=ticket))
        self.assertEqual(r.status_code, 403, r.content)

    def test_size_limit(self):
        # 超限内容 base64 后约 6.7MB，先被平台请求体上限（413）或视图校验（400）拒
        r = self._post(self._payload(content=b"x" * (5 * 1024 * 1024 + 1)))
        self.assertIn(r.status_code, (400, 413), r.content)
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_type_whitelist(self):
        for bad in ("tool.exe", "script.sh", "noext"):
            r = self._post(self._payload(filename=bad))
            self.assertEqual(r.status_code, 400, f"{bad}: {r.content}")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_invalid_base64_rejected(self):
        payload = self._payload()
        payload["content_base64"] = "!!not-base64!!"
        r = self._post(payload)
        self.assertEqual(r.status_code, 400, r.content)

    def test_same_name_conflict_appends_sequence(self):
        r1 = self._post(self._payload())
        r2 = self._post(self._payload())
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        a1, a2 = FileAsset.objects.order_by("created_at")
        self.assertTrue(str(a1.asset.name).endswith("/report.csv"))
        self.assertTrue(str(a2.asset.name).endswith("/report(2).csv"))

    def test_path_traversal_sanitized(self):
        r = self._post(self._payload(filename="../../etc/passwd.csv"))
        self.assertEqual(r.status_code, 200, r.content)
        asset = FileAsset.objects.order_by("-created_at").first()
        name = str(asset.asset.name)
        self.assertNotIn("..", name)
        self.assertNotIn("/", name.rsplit(f"agent-output/{self.execution.id}/n_gen/", 1)[-1])
