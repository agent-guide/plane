# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""stream_agent_turn 网关原始帧映射契约测试（协议 v2 §六）。

不 mock 生成器本身——以假 opener 喂真实网关 SSE 帧序列，验证：
- tool_call 两种形态（发起 {calls} / 结果 {name,output}）→ stage 事件
- delta 只取增量文本；done 收口（stop_reason 透传）
- error 事件嵌套信封 → AgentTurnError（code 取嵌套 error_type）
- 会话参数分叉（acp 用 thread_id / builtin 用 session_id）
"""

import json
from unittest.mock import patch

from django.test import SimpleTestCase

from plane.orchestration.chat import stream_agent_turn
from plane.orchestration.worker import AgentTurnError


def _sse(*frames):
    """frames: (event, data) → 网关原始 SSE 字节行列表。"""
    lines = []
    for event, data in frames:
        lines.append(f"event: {event}\n".encode())
        lines.append(f"data: {json.dumps(data)}\n\n".encode())
    return lines


class _FakeResponse:
    def __init__(self, chunks): self._chunks = list(chunks)
    def __iter__(self): return iter(self._chunks)
    def read(self): return b"".join(self._chunks)
    def __enter__(self): return self
    def __exit__(self, *a): return False


class _FakeOpener:
    """按调用序返回脚本化响应：JSON（部署/invocation）或 SSE（turn）。

    DELETE（turn 显式取消）返回固定应答，不消耗脚本队列——AgentTurnClient
    在提前关流/异常时通过代理 DELETE 取消，脚本无需另排响应。"""

    def __init__(self, responses): self.responses = list(responses)

    def open(self, req, timeout=None):
        if req.get_method() == "DELETE":
            return _FakeResponse([b'{"status":"cancellation_requested"}'])
        item = self.responses.pop(0)
        if isinstance(item, list):  # SSE 帧行列表
            return _FakeResponse(item)
        return _FakeResponse([json.dumps(item).encode()])

    def __call__(self): return self


DEPLOYMENT = {"id": "deployment:t1:d1", "definitionId": "agent:t1:analyst",
              "lifecycleState": "active", "appliedReleaseNumber": 1}


def _setup(runtime_type="builtin"):
    """三段式脚本：GET deployments → GET releases（runtime 快照）→ POST invocation。"""
    return [
        {"items": [DEPLOYMENT]},
        {"items": [{"number": 1, "snapshot": {"runtime": {"type": runtime_type}}}]},
        {"id": "inv-1"},
    ]


class StreamAgentTurnMappingTests(SimpleTestCase):
    def setUp(self):
        # 部署快照缓存跨用例保留；本组脚本依赖固定的三次准备请求序列。
        from plane.orchestration import direct_call
        direct_call._RUNTIME_CACHE.clear()

    def _run(self, opener):
        events = []
        # 本组测试契约是 agwmngr 帧映射；call_mode 必须钉死 agwmngr，否则
        # 环境 ORCHESTRATION_AGENT_CALL_MODE=gateway 时走进直调分支（要工作区
        # 绑定）假红——测试与传输模式解耦（gateway 路径有 test_direct_call 覆盖）
        connection = type("Conn", (), {"base_url": "http://mgr", "tenant_id": "t1", "token": "app-token"})()
        with patch("plane.orchestration.agent_turn._local_opener", opener), \
             patch("plane.orchestration.direct_call.resolve_connection_safe", return_value=connection), \
             patch("plane.orchestration.direct_call.call_mode", return_value="agwmngr"):
            for ev in stream_agent_turn(agent_definition_id="agent:t1:analyst",
                                        prompt="hi", session_hint="s1", workspace_id="ws-1"):
                events.append(ev)
        return events

    def test_tool_call_and_delta_and_done_mapping(self):
        sse = _sse(
            ("session", {"session_id": "s1"}),
            ("tool_call", {"data": {"calls": [
                {"name": "read_url", "arguments": "{}"}]}}),
            ("tool_call", {"data": {"name": "read_url", "output": "{...}"}}),
            ("delta", {"text": "解析"}),
            ("delta", {"text": "完成"}),
            ("done", {"data": {"stop_reason": "end_turn"}}),
        )
        opener = _FakeOpener(_setup() + [sse])
        events = self._run(opener)
        self.assertEqual(events, [
            {"type": "stage", "phase": "tool", "label": "正在调用 read_url…"},
            {"type": "stage", "phase": "tool", "label": "已完成 read_url", "out": "{...}"},
            {"type": "delta", "text": "解析"},
            {"type": "delta", "text": "完成"},
            {"type": "done", "stopReason": "end_turn"},
        ])

    def test_error_envelope_nested_error_type(self):
        sse = _sse(("error", {"data": {"error_type": "rate_limit", "message": "限额"}}))
        opener = _FakeOpener(_setup() + [sse])
        with self.assertRaises(AgentTurnError) as ctx:
            list(self._run(opener))
        self.assertEqual(ctx.exception.code, "rate_limit")

    def test_multiple_tools_split_into_stages(self):
        """builtin 多调用帧拆成逐工具 stage（2026-12-11）：旧「、」拼接致
        start/end 配对错位、看板丢工具行（read_attachment 实证）。"""
        sse = _sse(("tool_call", {"data": {"calls": [
            {"name": "url_reader"}, {"name": "read_url"}]}}))
        opener = _FakeOpener(_setup() + [sse])
        events = self._run(opener)
        labels = [e["label"] for e in events if "label" in e]
        self.assertEqual(labels, ["正在调用 url_reader…", "正在调用 read_url…"])

    def test_acp_sessionupdate_tool_call_mapping(self):
        """ACP（sessionUpdate 协议）tool_call 形态 → stage；title 剥网关服务前缀。"""
        long_cmd = "date '+%H:%M' && python3 -c \"\nfrom openpyxl import load_workbook\nprint(1)\""
        sse = _sse(
            ("tool_call", {"data": {"sessionUpdate": "tool_call", "toolCallId": "c1",
                                    "title": "agwmngr_service0_read_url",
                                    "status": "pending"}}),
            ("tool_call", {"data": {"sessionUpdate": "tool_call_update", "toolCallId": "c1",
                                    "status": "in_progress",
                                    "title": "agwmngr_service0_read_url"}}),
            ("tool_call", {"data": {"sessionUpdate": "tool_call_update", "toolCallId": "c1",
                                    "status": "completed", "content": "..."}}),
            # bash 工具：title=完整命令——压成单行，不截断（对齐 Claude Code）
            ("tool_call", {"data": {"sessionUpdate": "tool_call", "toolCallId": "c2",
                                    "title": long_cmd, "status": "pending"}}),
            ("delta", {"text": "结果"}),
            ("done", {"data": {}}),
        )
        opener = _FakeOpener([
            {"items": [dict(DEPLOYMENT, id="deployment:t1:d-su")]},
            {"items": [{"number": 1, "snapshot": {"runtime": {"type": "acp"}}}]},
            {"id": "inv-1"},
            sse,
        ])
        events = self._run(opener)
        self.assertEqual([e for e in events if e["type"] == "stage"], [
            {"type": "stage", "phase": "tool", "label": "正在调用 read_url…"},
            {"type": "stage", "phase": "tool", "label": "正在调用 read_url…"},
            # completed 帧无 title（真实 ACP 流实证），按 toolCallId 回查名字
            {"type": "stage", "phase": "tool", "label": "已完成 read_url", "out": "..."},
            # bash 长命令：换行压成空格、全量保留（容器换行）
            {"type": "stage", "phase": "tool",
             "label": f"正在调用 {' '.join(long_cmd.split())}…"},
        ])

    def test_acp_runtime_uses_thread_id(self):
        """acp 型 runtime 的 turn 请求体带 thread_id 而非 session_id。

        独立 deployment id——_resolve_runtime_type 有进程级缓存，复用 id 会
        命中前一个用例的 builtin 结果。
        """
        seen = {}

        class _Capture(_FakeOpener):
            def open(self, req, timeout=None):
                if "turn" in req.full_url:
                    seen["acp_body"] = json.loads(req.data.decode())
                return super().open(req, timeout=timeout)

        acp_deployment = dict(DEPLOYMENT, id="deployment:t1:d-acp")
        cap = _Capture([
            {"items": [acp_deployment]},
            {"items": [{"number": 1, "snapshot": {"runtime": {"type": "acp"}}}]},
            {"id": "inv-1"},
            _sse(("done", {"data": {}})),
        ])
        self._run(cap)
        self.assertIn("thread_id", seen["acp_body"])
        self.assertNotIn("session_id", seen["acp_body"])
