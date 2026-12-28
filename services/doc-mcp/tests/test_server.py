# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""doc-mcp 契约测试（协议 v2 设计 §九：契约双向锁定，防漂移）。

覆盖：read_url 工具契约（各类型解析/超限/缺参/类型分发）、manifest 与 server
工具名一致性（12-11 改名漏改 stdio.py 的回归锁）、SSRF 防护、MCP 协议形状
（initialize/tools/list/tools/call isError）、stdio 传输入口。纯单元级（不起服务）。
"""
import base64
import io
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server  # noqa: E402


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class TestReadUrlContract:
    def test_txt_base64(self):
        r = server.call_read_url({"content_base64": _b64("你好\nworld".encode()), "filename": "a.txt"})
        assert r["text"] == "你好\nworld"
        assert r["mime_type"] == "text/plain"
        assert r["truncated"] is False

    def test_xlsx_real_document(self):
        import openpyxl
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = "数据"
        ws.append(["列A", "列B"]); ws.append([1, "x"])
        buf = io.BytesIO(); wb.save(buf)
        r = server.call_read_url({"content_base64": _b64(buf.getvalue()), "filename": "d.xlsx"})
        assert "工作表：数据" in r["text"] and "列A | 列B" in r["text"]
        assert r["mime_type"].endswith("spreadsheetml.sheet")

    def test_xls_real_document(self):
        # Excel 97-2003 二进制表格（.xls）：与 Plane 共用解析包，走 xlrd（openpyxl 读不了）。
        # 样本用 Plane 侧同一份夹具，两边的解析行为不会漂移
        fixture = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..",
                               "apps", "api", "plane", "orchestration", "tests", "fixtures", "attachment-legacy.xls")
        with open(os.path.normpath(fixture), "rb") as f:
            r = server.call_read_url({"content_base64": _b64(f.read()), "filename": "https://example.com/d.xls"})
        assert "工作表：客服部" in r["text"] and "一般贸易 | 2025-11-21 | 1250.5 | True" in r["text"]
        assert "工作表：备注" in r["text"]

    def test_docx_real_document(self):
        import docx
        d = docx.Document(); d.add_paragraph("草稿内容")
        buf = io.BytesIO(); d.save(buf)
        r = server.call_read_url({"content_base64": _b64(buf.getvalue()), "filename": "d.docx"})
        assert "草稿内容" in r["text"]

    def test_html_extracts_body_not_source(self):
        html = "<html><head><link href='http://x/a.css'></head><body><p>正文内容</p></body></html>"
        r = server.call_read_url({"content_base64": _b64(html.encode()), "filename": "a.html"})
        assert "正文内容" in r["text"] and "a.css" not in r["text"] and "<p>" not in r["text"]

    def test_content_type_overrides_unreliable_url_ext(self):
        """URL 根路径扩展名不可靠（example.com→com），content-type 优先判型。"""
        assert server._resolve_ext("example.com", "text/html") == "html"
        assert server._resolve_ext("download.pdf", "application/pdf") == "pdf"
        assert server._resolve_ext("file.docx", "") == "docx"  # 无 ct 回退扩展名

    def test_size_limit_rejects_oversize(self):
        with pytest.raises(ValueError, match="上限"):
            server.call_read_url({"content_base64": _b64(b"x" * (server.MAX_BYTES + 1)), "filename": "a.txt"})

    def test_missing_filename_for_base64(self):
        with pytest.raises(ValueError, match="filename"):
            server.call_read_url({"content_base64": _b64(b"hi")})

    def test_both_or_neither_input_rejected(self):
        with pytest.raises(ValueError, match="二选一"):
            server.call_read_url({"content_base64": _b64(b"x"), "url": "https://e.com/a.txt",
                                        "filename": "a.txt"})
        with pytest.raises(ValueError, match="二选一"):
            server.call_read_url({})

    def test_unsupported_type_message(self):
        with pytest.raises(ValueError, match="不支持"):
            server.call_read_url({"content_base64": _b64(b"\x89PNG"), "filename": "x.png"})

    def test_truncation_flag(self):
        long_text = "字" * (server.MAX_TEXT_CHARS + 100)
        r = server.call_read_url({"content_base64": _b64(long_text.encode()), "filename": "a.txt"})
        assert len(r["text"]) == server.MAX_TEXT_CHARS and r["truncated"] is True


class TestSSRF:
    def test_loopback_rejected(self):
        with pytest.raises(ValueError, match="内网"):
            server.assert_public_host("127.0.0.1")

    def test_private_rejected(self):
        with pytest.raises(ValueError, match="内网"):
            server.assert_public_host("192.168.1.1")

    def test_unresolvable_rejected(self):
        with pytest.raises(ValueError, match="无法解析"):
            server.assert_public_host("nonexistent.invalid.example")

    def test_url_input_loopback_rejected(self):
        with pytest.raises(ValueError, match="内网"):
            server.call_read_url({"url": "http://10.0.0.5/doc.pdf"})


class TestMcpProtocol:
    def test_initialize_shape(self):
        status, resp = server.handle_message({"id": 1, "method": "initialize",
                                              "params": {"protocolVersion": "2025-06-18"}})
        assert status == 200
        result = resp["result"]
        assert result["serverInfo"]["name"] == "doc-mcp"
        assert result["capabilities"]["tools"]["listChanged"] is False

    def test_tools_list_contract(self):
        _, resp = server.handle_message({"id": 2, "method": "tools/list", "params": {}})
        tool = resp["result"]["tools"][0]
        assert tool["name"] == "read_url"
        # 描述必须含「何时调/不调」的 prompt 工程约束：与 read_attachment 划界
        assert "read_attachment" in tool["description"] and "网址" in tool["description"]
        assert tool["inputSchema"]["type"] == "object"

    def test_tools_call_error_is_isError_not_protocol_error(self):
        _, resp = server.handle_message({"id": 3, "method": "tools/call", "params": {
            "name": "read_url", "arguments": {"content_base64": _b64(b"x"), "filename": "x.png"}}})
        assert resp["result"]["isError"] is True  # 工具错误走 isError（回传 agent），非 JSON-RPC error

    def test_unknown_tool(self):
        _, resp = server.handle_message({"id": 4, "method": "tools/call", "params": {
            "name": "nope", "arguments": {}}})
        assert resp["result"]["isError"] is True

    def test_notification_no_reply(self):
        status, resp = server.handle_message({"method": "notifications/initialized"})
        assert status == 202 and resp is None


class TestBundleContract:
    """包自洽性：manifest 声明的工具必须与网关实际启动的 stdio 进程一致。

    12-11 改名只改了 server.py/manifest，漏改 stdio.py，导致部署校验
    "Release tool is unavailable" —— 这里把三者锁死，同类漂移直接测试失败。
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def _manifest_tools(self):
        with open(os.path.join(self.ROOT, "manifest.json"), encoding="utf-8") as handle:
            return [tool["name"] for tool in json.load(handle)["tools"]]

    def test_manifest_matches_server_tools(self):
        assert self._manifest_tools() == [tool["name"] for tool in server.TOOLS]

    def test_stdio_transport_lists_manifest_tools(self):
        import subprocess
        process = subprocess.run(
            [sys.executable, os.path.join(self.ROOT, "stdio.py")],
            input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
            capture_output=True, text=True, timeout=30, cwd=self.ROOT,
        )
        assert process.returncode == 0, process.stderr
        reply = json.loads(process.stdout.strip().splitlines()[-1])
        assert [tool["name"] for tool in reply["result"]["tools"]] == self._manifest_tools()
