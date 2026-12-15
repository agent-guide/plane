# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""invoke_agent_node 会话字段自适应（builtin vs ACP）单元测试。

2026-11-15 A1 定案：运行时类型在 turn 前由发布快照（snapshot.runtime.type）
**前置解析**，builtin 带 session_id、ACP 带 thread_id——不再用「先 builtin
后按 400 报错文案换 ACP」的试探（旧试探测试已随实现下线）。

本组测试契约是 **agwmngr 传输**的帧/载荷映射：脚本化 `_local_opener.open`
喂「部署→发布→调用上下文→turn SSE」四段响应，断言 turn 载荷的会话字段；
与网关直调（gateway）路径解耦（gateway 分支由 test_direct_call 覆盖）。
"""

import io
import json
from unittest import mock

from plane.orchestration import worker


def _sse_response(events: list[tuple[str, dict]]) -> io.BytesIO:
    """Build an SSE byte stream from (event_type, payload) pairs."""
    lines = []
    for event_type, payload in events:
        lines.append(f"event: {event_type}")
        lines.append(f"data: {json.dumps(payload)}")
    lines.append("data: [DONE]")
    return io.BytesIO("\n".join(lines).encode())


class _SSEResponse:
    """turn 流式响应：按行迭代（SSE 逐事件）。"""

    def __init__(self, stream: io.BytesIO):
        self._stream = stream

    def __iter__(self):
        return iter(self._stream.readlines())

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _JSONResponse:
    """部署/发布/上下文响应：`.read()` 返回 JSON 字节（call() 读 body）。"""

    def __init__(self, obj: dict | list):
        self._body = json.dumps(obj).encode()

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _ScriptedOpener:
    """按调用序返回脚本化响应，并记录每次 `open(req)` 的请求对象。"""

    def __init__(self, responses: list):
        self._responses = list(responses)
        self.calls = []

    def open(self, req, timeout=None):
        self.calls.append(req)
        return self._responses.pop(0)

    def __call__(self):
        return self


def _invoke(runtime_type: str, turn_responses: list) -> tuple[str, _ScriptedOpener]:
    """以 agwmngr 传输跑一次 invoke_agent_node，返回 (回复, opener)。

    四段脚本响应（与 invoke_agent_node 的调用序一一对应）：
    ① GET /deployments → ② GET /agents/{id}/releases（runtime 快照）→
    ③ POST /deployments/{id}/invocations → ④ turn SSE。
    """
    opener = _ScriptedOpener([
        _JSONResponse({"items": [{
            "id": "deployment:demo:1",
            "definitionId": "agent:demo:reviewer",
            "lifecycleState": "active",
            "appliedReleaseNumber": 1,
        }]}),
        _JSONResponse({"items": [{"number": 1, "snapshot": {"runtime": {"type": runtime_type}}}]}),
        _JSONResponse({"id": "invocation-demo-1"}),
        *turn_responses,
    ])
    # 同一部署在不同用例使用不同 runtime 快照；清缓存以固定脚本化调用序。
    from plane.orchestration import direct_call
    direct_call._RUNTIME_CACHE.clear()
    # call_mode 钉死 agwmngr：环境 ORCHESTRATION_AGENT_CALL_MODE=gateway 时不走直调
    connection = mock.MagicMock(base_url="http://mgr", tenant_id="t1", token="app-token")
    with mock.patch.object(worker, "_local_opener", opener), \
         mock.patch("plane.orchestration.direct_call.resolve_connection_safe", return_value=connection), \
         mock.patch("plane.orchestration.direct_call.call_mode", return_value="agwmngr"):
        reply = worker.invoke_agent_node(
            agent_definition_id="agent:demo:reviewer", prompt="审单", session_hint="exec-1:node-a",
            workspace_id="ws-1")
    return reply, opener


def test_builtin_sends_session_id():
    """builtin 员工：turn 载荷带 session_id，不带 thread_id。"""
    reply, opener = _invoke("builtin", [_SSEResponse(_sse_response([("delta", {"text": "结论：通过"})]))])

    assert reply == "结论：通过"
    turn_req = opener.calls[-1]
    assert json.loads(turn_req.data) == {"input": "审单", "session_id": "exec-1:node-a"}


def test_acp_sends_thread_id():
    """ACP 员工：turn 载荷带 thread_id，不带 session_id（ACP session 由网关分配）。"""
    reply, opener = _invoke("acp", [_SSEResponse(_sse_response(
        [("delta", {"text": "已暂存 DEC2026"}), ("delta", {"text": "123"})]))])

    assert reply == "已暂存 DEC2026123"
    turn_req = opener.calls[-1]
    assert json.loads(turn_req.data) == {"input": "审单", "thread_id": "exec-1:node-a"}
