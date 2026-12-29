# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""agent 产出文件上传（attachment-url-pipeline §三）：upload_file 工具 →
plane 内部端点 → FileAsset（agent_generated 元数据）——票据即归属、
fail-closed 过期拒、大小/类型白名单、内容须为 UTF-8 文本、同名追加序号、
存储前缀 agent-output/。

请求形态（2026-12-29）：请求体是文件的 UTF-8 字节（text/plain），文件名
（百分号编码）与票据走请求头；不做 base64——膨胀 1/3，会被平台请求体上限
先拦下，标称 5MB 的文件实际传不上去。"""

import os
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.core.files import storage as storage_mod
from django.core.files.storage import InMemoryStorage
from django.test import TestCase, Client, override_settings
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

MB = 1024 * 1024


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
        # 平台请求体上限取默认值，不随环境变量漂移
        override = override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=5 * MB)
        override.enable()
        self.addCleanup(override.disable)

    UPLOAD_URL = "/api/internal/platform-tools/uploads/"
    TEXT = "text/plain; charset=utf-8"

    def _post(self, content="col1,col2\n1,x\n", filename="report.csv", ticket=None,
              token="up-token", content_type=None):
        """工具的实际发法：请求体是文件的 UTF-8 字节，文件名（百分号编码）与票据走请求头"""
        body = content.encode("utf-8") if isinstance(content, str) else content
        ct = content_type or self.TEXT
        return self.client.post(
            self.UPLOAD_URL, body, ct,
            # 测试客户端对空请求体不发 Content-Type，显式补上
            **({"CONTENT_TYPE": ct} if not body else {}),
            HTTP_X_ORCHESTRATION_TOKEN=token,
            HTTP_X_ORCHESTRATION_FILENAME=quote(filename),
            HTTP_X_ORCHESTRATION_TICKET=ticket or _issue_tool_grant(str(self.execution.id), "n_gen"))

    def _stored_bytes(self, asset):
        # 调用时再取 default_storage——setUp 把它换成了内存存储
        with storage_mod.default_storage.open(asset.asset.name, "rb") as fh:
            return fh.read()

    def test_happy_path_creates_agent_file_asset(self):
        r = self._post()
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
        r = self._post(token="wrong")
        self.assertEqual(r.status_code, 401, r.content)

    def test_invalid_ticket_rejected(self):
        r = self._post(ticket="deadbeefdead")
        self.assertEqual(r.status_code, 403, r.content)

    def test_expired_ticket_rejected(self):
        ticket = _issue_tool_grant(str(self.execution.id), "n_gen")
        PlatformToolGrant.objects.filter(ticket=ticket).update(
            expires_at=dj_tz.now() - timedelta(seconds=1))
        r = self._post(ticket=ticket)
        self.assertEqual(r.status_code, 403, r.content)

    def test_documented_5mb_limit_is_reachable(self):
        # 上限标称 5MB：恰好 5MB 必须传得上去（base64 膨胀时会被请求体上限拦成 413）
        head = "\ufeff运单号,品名\n".encode("utf-8")
        body = head + b"x" * (5 * MB - len(head))
        r = self._post(content=body, filename="满额.csv")
        self.assertEqual(r.status_code, 200, r.content[:200])
        self.assertEqual(r.json()["size"], 5 * MB)
        asset = FileAsset.objects.get()
        self.assertEqual(asset.size, float(5 * MB))
        self.assertEqual(self._stored_bytes(asset), body)

    def test_size_limit(self):
        # 超过 5MB：先被平台请求体上限（413）拦下，到不了视图
        r = self._post(content=b"x" * (5 * MB + 1))
        self.assertIn(r.status_code, (400, 413), r.content)
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_endpoint_rechecks_size_itself(self):
        # 平台请求体上限调高时，端点自身的 5MB 复检仍然生效
        with override_settings(DATA_UPLOAD_MAX_MEMORY_SIZE=8 * MB):
            r = self._post(content=b"x" * (5 * MB + 1), filename="超限.txt")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "file too large")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_type_whitelist(self):
        for bad in ("tool.exe", "script.sh", "noext"):
            r = self._post(filename=bad)
            self.assertEqual(r.status_code, 400, f"{bad}: {r.content}")
            self.assertEqual(r.json()["error"], "unsupported file type")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_body_must_be_plain_text_bytes(self):
        # 把文件内容放进 JSON/base64 是已作废的发法——明确拒绝，不把 JSON 文本当文件内容落盘
        r = self.client.post(
            self.UPLOAD_URL, b'{"content_base64": "YSxiCg=="}', content_type="application/json",
            HTTP_X_ORCHESTRATION_TOKEN="up-token",
            HTTP_X_ORCHESTRATION_FILENAME="report.csv",
            HTTP_X_ORCHESTRATION_TICKET=_issue_tool_grant(str(self.execution.id), "n_gen"))
        self.assertEqual(r.status_code, 415, r.content)
        self.assertEqual(r.json()["error"], "content type must be text/plain")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_empty_content_rejected(self):
        r = self._post(content=b"")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "empty file")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_filename_and_ticket_come_from_headers(self):
        r = self.client.post(self.UPLOAD_URL, b"a,b\n1,2\n", content_type=self.TEXT,
                             HTTP_X_ORCHESTRATION_TOKEN="up-token")
        self.assertEqual(r.status_code, 403, r.content)  # 缺票据头：按无效票据处理
        r = self._post(filename="对账单 明细.csv")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["filename"], "对账单 明细.csv")

    def test_binary_formats_rejected(self):
        # 数字员工只传明文——xlsx/docx/pdf 等二进制文件无法由明文生成，服务端与工具同规则拒绝
        for bad in ("报关单.xlsx", "合同.docx", "单据.pdf", "图.png", "图.jpg"):
            r = self._post(filename=bad)
            self.assertEqual(r.status_code, 400, f"{bad}: {r.content}")
            self.assertEqual(r.json()["error"], "unsupported file type")
        for good in ("报关单.csv", "说明.txt", "执行报告.md", "备注.markdown", "数据.json", "a.xml", "a.html", "a.htm",
                     "运行.log", "配置.yaml", "配置.yml"):
            self.assertEqual(self._post(filename=good).status_code, 200, good)

    def test_non_utf8_content_rejected(self):
        # GBK 编码的中文 / 乱码字节：明示拒绝并给出原因，不落坏文件
        for raw in ("中文报表".encode("gbk"), b"\xff\xfe\x00i", b"ok\xff\xfe", b"\xed\xa0\x80"):
            r = self._post(content=raw)
            self.assertEqual(r.status_code, 400, f"{raw!r}: {r.content}")
            self.assertEqual(r.json()["error"], "content is not utf-8 text")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_chinese_text_stored_byte_exact(self):
        # 工具发来的形态：CSV 带 UTF-8 BOM + 中文 + 多行——落盘字节逐字节一致
        content = "\ufeff运单号,品名,金额\nYH001,棉布,1250.5\nYH002,化纤😀,98\n".encode("utf-8")
        r = self._post(content=content, filename="对账单.csv")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["size"], len(content))
        asset = FileAsset.objects.get(id=r.json()["file_id"])
        self.assertEqual(self._stored_bytes(asset), content)
        self.assertTrue(str(asset.asset.name).endswith("/n_gen/对账单.csv"))

    def test_same_name_conflict_appends_sequence(self):
        r1 = self._post()
        r2 = self._post()
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        a1, a2 = FileAsset.objects.order_by("created_at")
        self.assertTrue(str(a1.asset.name).endswith("/report.csv"))
        self.assertTrue(str(a2.asset.name).endswith("/report(2).csv"))

    def test_path_traversal_sanitized(self):
        r = self._post(filename="../../etc/passwd.csv")
        self.assertEqual(r.status_code, 200, r.content)
        asset = FileAsset.objects.order_by("-created_at").first()
        name = str(asset.asset.name)
        self.assertNotIn("..", name)
        self.assertNotIn("/", name.rsplit(f"agent-output/{self.execution.id}/n_gen/", 1)[-1])

    def test_prompt_tells_agent_plain_text_and_text_types(self):
        # 平台工具纪律段与工具规格一致：传明文、只收文本类文件——不能再让模型去编码
        from plane.orchestration.worker import _platform_tools_discipline
        text = _platform_tools_discipline(execution_id=str(self.execution.id), node_key="n_gen")
        self.assertIn("content 直接传明文（不要编码）", text)
        self.assertIn("csv/txt/md/json/xml/html 等", text)
        self.assertIn('format="xlsx"、content 传表格的 CSV 文本（每次一张表）', text)
        self.assertIn("docx/pdf 等其他二进制文件暂不支持，请改存为 txt 或 csv", text)
        self.assertIn("上传失败时把内容以文本形式直接输出", text)
        self.assertNotIn("base64", text)

    def _post_fmt(self, content, filename, fmt=None):
        headers = dict(HTTP_X_ORCHESTRATION_TOKEN="up-token",
                       HTTP_X_ORCHESTRATION_FILENAME=quote(filename),
                       HTTP_X_ORCHESTRATION_TICKET=_issue_tool_grant(str(self.execution.id), "n_gen"))
        if fmt is not None:
            headers["HTTP_X_ORCHESTRATION_FORMAT"] = fmt
        return self.client.post(self.UPLOAD_URL, content, self.TEXT, **headers)

    # ---- format=xlsx：平台代为转换（数字员工交 CSV 文本，服务端生成真正的 Excel）----

    XLSX_CSV = (
        "\ufeff运单号,品名,金额,备注\n"
        "00123,棉布,1250.5,一般贸易\n"
        "6228480000000000000,化纤😀,98,\"含,逗号\"\n"
        "\"=SUM(1,2)\",制单完成,,\n"
    )

    def _load_stored_xlsx(self, asset):
        import io

        from openpyxl import load_workbook
        return load_workbook(io.BytesIO(self._stored_bytes(asset)))

    def test_xlsx_format_converts_csv_to_real_excel(self):
        r = self._post_fmt(self.XLSX_CSV.encode("utf-8"), "报关要素核对表.xlsx", fmt="xlsx")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["filename"], "报关要素核对表.xlsx")
        asset = FileAsset.objects.get(id=body["file_id"])
        stored = self._stored_bytes(asset)
        self.assertTrue(stored.startswith(b"PK"), "落盘的必须是真正的 xlsx（zip 压缩包）")
        self.assertEqual(asset.size, float(len(stored)))
        wb = self._load_stored_xlsx(asset)
        ws = wb.active
        self.assertEqual(ws.title, "报关要素核对表")
        # 语义规则：全文本——前导零、19 位单号、= 开头、逗号引号、表情逐字一致
        self.assertEqual([c.value for c in ws[1]], ["运单号", "品名", "金额", "备注"])
        self.assertEqual([c.value for c in ws[2]], ["00123", "棉布", "1250.5", "一般贸易"])
        self.assertEqual([c.value for c in ws[3]][0], "6228480000000000000")
        self.assertEqual([c.value for c in ws[3]][3], "含,逗号")
        self.assertEqual([c.value for c in ws[4]][0], "=SUM(1,2)")
        # 有值的格必须全是文本（尾部空维度格 data_type 为 n，不在检查范围）
        self.assertTrue(all(cell.data_type == "s" for row in ws.iter_rows() for cell in row if cell.value is not None))
        # 平台自己的读取链路（下游数字员工）能解析这个文件
        from plane.orchestration.attachment_parse import parse_attachment_bytes
        text = parse_attachment_bytes("报关要素核对表.xlsx", stored)
        self.assertIn("运单号 | 品名", text)
        self.assertIn("00123", text)

    def test_xlsx_format_requires_xlsx_filename(self):
        r = self._post_fmt(b"a,b\n1,2\n", "报表.csv", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "xlsx format requires a .xlsx filename")
        r = self._post_fmt(b"a,b\n1,2\n", "报表", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_unknown_format_rejected(self):
        r = self._post_fmt(b"a,b\n1,2\n", "报表.csv", fmt="pdf")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "unsupported format")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_xlsx_empty_table_rejected(self):
        r = self._post_fmt("\n\n,\n", "空表.xlsx", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "empty file")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_xlsx_row_and_column_limits(self):
        from unittest.mock import patch as _patch
        from plane.orchestration import xlsx_convert
        with _patch.object(xlsx_convert, "MAX_ROWS", 3):
            r = self._post_fmt(b"a\n1\n2\n3\n4\n", "多行.xlsx", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "too many rows")
        with _patch.object(xlsx_convert, "MAX_COLUMNS", 2):
            r = self._post_fmt(b"a,b,c\n1,2,3\n", "多列.xlsx", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "too many columns")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_xlsx_converted_size_rechecked(self):
        # 转换结果同样受 5MB 复检——把上限临时调小验证这条路径真的在检
        from unittest.mock import patch as _patch
        from plane.orchestration import views as orch_views
        with _patch.object(orch_views, "UPLOAD_MAX_BYTES", 1024):
            r = self._post_fmt(self.XLSX_CSV.encode("utf-8"), "超限.xlsx", fmt="xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "file too large")
        self.assertEqual(FileAsset.objects.count(), 0)

    def test_xlsx_same_name_appends_sequence(self):
        r1 = self._post_fmt(self.XLSX_CSV.encode("utf-8"), "对账.xlsx", fmt="xlsx")
        r2 = self._post_fmt(self.XLSX_CSV.encode("utf-8"), "对账.xlsx", fmt="xlsx")
        self.assertEqual(r1.status_code, 200, r1.content)
        self.assertEqual(r2.status_code, 200, r2.content)
        a1, a2 = FileAsset.objects.order_by("created_at")
        self.assertTrue(str(a1.asset.name).endswith("/对账.xlsx"))
        self.assertTrue(str(a2.asset.name).endswith("/对账(2).xlsx"))

    def test_text_format_unchanged_without_format_header(self):
        # 不带 format 头：行为与之前完全一致（文本白名单口径）
        r = self._post_fmt(b"a,b\n1,2\n", "报表.xlsx")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["error"], "unsupported file type")
        r = self._post_fmt(b"a,b\n1,2\n", "报表.csv")
        self.assertEqual(r.status_code, 200, r.content)
