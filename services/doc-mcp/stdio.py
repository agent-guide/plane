# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""doc-mcp stdio 传输入口（Stdio MCP Bundle 用，uv 运行时）。

协议与 server.py handle_message 同构（HTTP/stdio 共用语义）；日志走 stderr。
"""
from __future__ import annotations

import json
import sys

from document_parsing import parse_attachment_url
from ssrf import assert_public_host

PROTOCOL_VERSION = "2025-06-18"
MAX_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 20_000
PARSE_TIMEOUT_SECONDS = 30

TOOLS = [{
    "name": "parse_document",
    "description": "解析文档内容（pdf/docx/xlsx/pptx/txt 等），返回提取的文本。支持 base64 文件内容或公网 URL 两种输入方式。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "content_base64": {"type": "string", "description": "文件内容（base64 编码）"},
            "filename": {"type": "string", "description": "文件名（含扩展名，用于格式识别）"},
            "url": {"type": "string", "description": "公网文件 URL（与 content_base64 二选一）"},
        },
        "required": [],
    },
}]


def call_parse_document(args):
    import base64
    import threading

    url = args.get("url")
    if url:
        from urllib.parse import urlparse
        host = urlparse(str(url)).hostname or ""
        assert_public_host(host)
        data, name = _fetch_url(str(url))
    else:
        b64 = str(args.get("content_base64") or "")
        data = base64.b64decode(b64) if b64 else b""
        name = str(args.get("filename") or "unknown")
    if len(data) > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB 上限")
    if not data:
        raise ValueError("内容为空：需提供 content_base64+filename 或 url")

    result = {}
    error = []

    def _run():
        try:
            text, truncated = parse_attachment_url(name, data, max_chars=MAX_TEXT_CHARS)
            result["text"] = text
            result["truncated"] = truncated
        except Exception as exc:
            error.append(str(exc))

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join(timeout=PARSE_TIMEOUT_SECONDS)
    if t.is_alive():
        raise TimeoutError(f"解析超时（>{PARSE_TIMEOUT_SECONDS}s）")
    if error:
        raise ValueError(error[0])

    return {
        "filename": name,
        "mime_type": _guess_mime(name),
        "text": result.get("text", ""),
        "truncated": result.get("truncated", False),
    }


def _fetch_url(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "doc-mcp/0.1"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = resp.read()
        cd = resp.headers.get("Content-Disposition", "")
        name = url.rsplit("/", 1)[-1] or "download"
        if "filename=" in cd:
            name = cd.split("filename=")[-1].strip('"')
    return data, name


def _guess_mime(name):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return {
        "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "txt": "text/plain", "md": "text/markdown",
    }.get(ext, "application/octet-stream")


def handle_message(msg):
    id_, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if method is None or method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": id_, "result": {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "doc-mcp", "version": "0.1.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": id_, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        try:
            if name != "parse_document":
                raise ValueError(f"未知工具：{name}")
            data = call_parse_document(args)
            sys.stderr.write(f"[doc-mcp stdio] parse_document({data['filename']}) ok\n")
            return {"jsonrpc": "2.0", "id": id_, "result": {
                "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "isError": False}}
        except Exception as exc:
            sys.stderr.write(f"[doc-mcp stdio] error: {exc}\n")
            return {"jsonrpc": "2.0", "id": id_, "result": {
                "content": [{"type": "text", "text": str(exc)}], "isError": True}}
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": -32601, "message": f"method not found: {method}"}}


if __name__ == "__main__":
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        reply = handle_message(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    sys.exit(0)
