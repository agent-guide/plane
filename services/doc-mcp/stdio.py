# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""doc-mcp stdio 传输入口（Stdio MCP Bundle 用，uv 运行时）。

协议、工具定义与解析逻辑全部复用 server.py（单一权威实现，防命名/行为漂移；
12-11 改名时本文件漏改，导致 manifest 声明 read_url、stdio 却只认 parse_document，
部署校验报 "Release tool is unavailable"）。stdout 只承载 JSON-RPC 报文，日志走 stderr。
"""
from __future__ import annotations

import json
import sys

from server import handle_message


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply = {"jsonrpc": "2.0", "id": None,
                     "error": {"code": -32700, "message": "parse error"}}
        else:
            try:
                _, reply = handle_message(message)
            except Exception as exc:  # noqa: BLE001 —— 单条报文出错不能终止会话
                reply = {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                         "error": {"code": -32603, "message": f"internal error: {exc}"}}
        if reply is None:
            continue
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
