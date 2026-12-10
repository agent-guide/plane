# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""worker 网关分支 mock 单测（gateway-direct-call-design-v2 §五 Phase 1 补）。

覆盖 invoke_agent_node 的 gateway 模式分支：
- 正常调用（SSE 流聚合回复）
- 401 一次重领（重领成功恢复 / 重领失败报过期）
- SSE error 事件（专属码透传）
- 部署不存在（not_deployed）
- 断连取消（SSE 流中断 → close 被调用）

mock 层：direct_call 模块函数 + _local_opener（网关 SSE 响应）。
"""
import json
import urllib.error
from unittest import mock

from django.test import TestCase

from plane.orchestration import direct_call as dc
from plane.orchestration.worker import AgentTurnError, invoke_agent_node


def _sse(*events):
    """构造 SSE 字节流（event: X\\ndata: {json}\\n\\n 格式）。"""
    lines = []
    for event_type, data in events:
        lines.append(f"event: {event_type}".encode())
        lines.append(f"data: {json.dumps(data)}".encode())
        lines.append(b"")
    return lines


class _MockSSE:
    """模拟 HTTP 响应（可迭代产 SSE 行 + 可 close）。"""

    def __init__(self, lines):
        self._lines = lines
        self.closed = False

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


_CONN = dc.DirectConnection(base_url="http://gw", route_path="/agents/a1",
                            binding_id="b1", application_id="app1", expires_at=0.0)

_SETUP = {
    "plane.orchestration.direct_call.call_mode": "gateway",
    "plane.orchestration.direct_call.resolve_connection_safe": mock.MagicMock(
        base_url="http://mgr", tenant_id="t1", token="app-token"),
    "plane.orchestration.direct_call.resolve_deployment": ("dep:1", "builtin"),
    "plane.orchestration.direct_call.connection_info": _CONN,
    "plane.orchestration.direct_call.claim_credential": "vk-test",
}


def _gateway_mocks():
    """公共 mock 组合：direct_call 模块全部函数 + agwmngr 上下文（invoke 顶部
    无条件调用的 _agwmngr_headers/_base，缺工作区时它们会先炸）。"""
    patches = []
    for name, retval in _SETUP.items():
        p = mock.patch(name, return_value=retval)
        patches.append(p)
    patches.append(mock.patch("plane.orchestration.worker._agwmngr_headers",
                              return_value={"Authorization": "Bearer x"}))
    patches.append(mock.patch("plane.orchestration.worker._agwmngr_base",
                              return_value="http://mgr"))
    return patches


class GatewayBranchTests(TestCase):
    """gateway 模式正常与异常路径。"""

    def setUp(self):
        self.patches = _gateway_mocks()
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _mock_turn_response(self, lines):
        resp = _MockSSE(lines)
        opener = mock.patch("plane.orchestration.worker._local_opener")
        m = opener.start()
        self.addCleanup(opener.stop)
        m.open.return_value = resp
        return resp

    def test_normal_call_returns_reply(self):
        """正常 SSE 流 → delta 聚合为完整回复。"""
        lines = _sse(
            ("delta", {"text": "你好"}),
            ("delta", {"text": "世界"}),
            ("done", {"stop_reason": "end_turn"}),
        )
        self._mock_turn_response(lines)
        reply = invoke_agent_node(
            agent_definition_id="agent:t1:x", prompt="hi",
            session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(reply, "你好世界")

    def test_trace_failed_tool_segment_keeps_error(self):
        """过程留痕：工具名不带平台前缀；失败段 status=failed 且保留执行器给的
        错误原文（看板点开可见原因）；取不到错误时不写空字段。"""
        cache_key = "c1"
        lines = _sse(
            ("tool_call", {"data": {"sessionUpdate": "tool_call", "toolCallId": cache_key,
                                    "title": "agwmngr_package37_create_work_order", "status": "pending"}}),
            ("tool_call", {"data": {"sessionUpdate": "tool_call_update", "toolCallId": cache_key,
                                    "status": "failed",
                                    "content": [{"type": "content",
                                                 "content": {"type": "text", "text": "服务内容名称未匹配"}}]}}),
            ("tool_call", {"data": {"sessionUpdate": "tool_call", "toolCallId": "c2",
                                    "title": "agwmngr_package37_query_biz_chain", "status": "pending"}}),
            ("tool_call", {"data": {"sessionUpdate": "tool_call_update", "toolCallId": "c2",
                                    "status": "failed"}}),
            ("done", {"stop_reason": "end_turn"}),
        )
        self._mock_turn_response(lines)
        events: list[dict] = []
        invoke_agent_node(
            agent_definition_id="agent:t1:x", prompt="hi",
            session_hint="s1", workspace_id="w1", total_timeout=10,
            trace_sink=events.append)
        tool_segments = [e for e in events if e.get("k") == "tool"]
        self.assertEqual([e["name"] for e in tool_segments if e["s"] == "start"],
                         ["create_work_order", "query_biz_chain"])
        failed_segments = [e for e in tool_segments if e.get("status") == "failed"]
        self.assertEqual([e["name"] for e in failed_segments],
                         ["create_work_order", "query_biz_chain"])
        self.assertEqual(failed_segments[0]["error"], "服务内容名称未匹配")
        self.assertNotIn("error", failed_segments[1])
        """SSE error 事件 → AgentTurnError（error_type 透传）。"""
        lines = _sse(("error", {"error_type": "rate_limit", "message": "too many"}))
        self._mock_turn_response(lines)
        with self.assertRaises(AgentTurnError) as ctx:
            invoke_agent_node(
                agent_definition_id="agent:t1:x", prompt="hi",
                session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(ctx.exception.code, "rate_limit")

    def test_sse_error_event_m1_nested_envelope_maps_code(self):
        """网关 M1 公共信封：error_type/message 嵌套在 data（12-09 契约漂移）。
        旧代码读顶层 error_type 恒落 agent_error；修复后读 data.error_type 归一
        到 plane 码（turn_limit_exceeded → rate_limit）。"""
        lines = _sse(("error", {
            "agent_id": "a1", "run_id": "r1", "session_id": "s1",
            "sequence": 31, "segment_index": 2,
            "data": {"error_type": "turn_limit_exceeded",
                     "message": "turn token budget exceeded: 12345 > 10000"},
        }))
        self._mock_turn_response(lines)
        with self.assertRaises(AgentTurnError) as ctx:
            invoke_agent_node(
                agent_definition_id="agent:t1:x", prompt="hi",
                session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(ctx.exception.code, "rate_limit")

    def test_sse_error_event_m1_nested_envelope_surfaces_message(self):
        """backend_timeout → timeout，且 detail 透出嵌套 data.message（不再空）。"""
        from plane.orchestration.worker import _normalize_agent_error
        lines = _sse(("error", {
            "agent_id": "a1", "run_id": "r1", "session_id": "s1",
            "sequence": 31, "segment_index": 2,
            "data": {"error_type": "backend_timeout", "message": "provider timed out"},
        }))
        self._mock_turn_response(lines)
        with self.assertRaises(AgentTurnError) as ctx:
            invoke_agent_node(
                agent_definition_id="agent:t1:x", prompt="hi",
                session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(ctx.exception.code, "timeout")
        norm = _normalize_agent_error(ctx.exception)
        self.assertEqual(norm["code"], "timeout")
        self.assertIn("provider timed out", norm["detail"])

    def test_turn_body_no_run_id(self):
        """run_id 不进载荷（北向禁传——网关自生成）。"""
        resp = _MockSSE(_sse(("done", {"stop_reason": "end_turn"})))
        opener = mock.patch("plane.orchestration.worker._local_opener")
        m = opener.start()
        self.addCleanup(opener.stop)
        m.open.return_value = resp
        invoke_agent_node(
            agent_definition_id="agent:t1:x", prompt="hi",
            session_hint="s1", workspace_id="w1", run_id="should-not-appear",
            total_timeout=10)
        # 验证 open 接到的 Request 的 data 里没有 run_id
        req = m.open.call_args[0][0]
        body = json.loads(req.data.decode())
        self.assertNotIn("run_id", body)
        self.assertEqual(body["session_id"], "s1")  # builtin 顶层 session_id


class Gateway401ReclaimTests(TestCase):
    """401 一次重领路径。"""

    def setUp(self):
        self.patches = _gateway_mocks()
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_401_then_reclaim_success(self):
        """第一次 401 → 重领 VK → 第二次成功。"""
        # mock 网关先 401 再成功
        ok_resp = _MockSSE(_sse(
            ("delta", {"text": "恢复"}),
            ("done", {"stop_reason": "end_turn"}),
        ))
        err = urllib.error.HTTPError("url", 401, "Unauthorized", {}, None)
        opener = mock.patch("plane.orchestration.worker._local_opener")
        m = opener.start()
        self.addCleanup(opener.stop)
        m.open.side_effect = [err, ok_resp]
        reply = invoke_agent_node(
            agent_definition_id="agent:t1:x", prompt="hi",
            session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(reply, "恢复")
        # claim_credential 被调了两次（初始 + force_refresh 重领）
        self.assertEqual(dc.claim_credential.call_count, 2)
        # 第二次带 force_refresh=True
        dc.claim_credential.assert_called_with(
            mock.ANY, mock.ANY, mock.ANY, mock.ANY, force_refresh=True)

    def test_401_reclaim_fails_raises_expired(self):
        """401 + 重领也失败 → gateway_credential_expired（不烧重试梯）。"""
        err = urllib.error.HTTPError("url", 401, "Unauthorized", {}, None)
        reclaim_err = urllib.error.HTTPError("url", 409, "Conflict", {}, None)
        opener = mock.patch("plane.orchestration.worker._local_opener")
        m = opener.start()
        self.addCleanup(opener.stop)
        m.open.side_effect = err  # 第一次 open 401
        # claim_credential(force_refresh=True) 也失败（raise HTTPError）
        dc.claim_credential.side_effect = [None, reclaim_err]
        with self.assertRaises(AgentTurnError) as ctx:
            invoke_agent_node(
                agent_definition_id="agent:t1:x", prompt="hi",
                session_hint="s1", workspace_id="w1", total_timeout=10)
        self.assertEqual(ctx.exception.code, "gateway_credential_expired")


class GatewaySetupErrorTests(TestCase):
    """部署/凭据解析失败。"""

    def test_deployment_not_found(self):
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="gateway"), \
             mock.patch("plane.orchestration.worker._agwmngr_headers", return_value={"Authorization": "Bearer x"}), \
             mock.patch("plane.orchestration.worker._agwmngr_base", return_value="http://mgr"), \
             mock.patch("plane.orchestration.direct_call.resolve_connection_safe",
                        return_value=mock.MagicMock()), \
             mock.patch("plane.orchestration.direct_call.resolve_deployment",
                        side_effect=dc.DirectCallError("not_deployed", "no deployment")):
            with self.assertRaises(AgentTurnError) as ctx:
                invoke_agent_node(
                    agent_definition_id="agent:t1:none", prompt="hi",
                    session_hint="s1", workspace_id="w1", total_timeout=10)
            self.assertEqual(ctx.exception.code, "not_deployed")

    def test_missing_workspace_raises(self):
        """gateway 模式缺 workspace_id → direct_binding_missing。"""
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="gateway"), \
             mock.patch("plane.orchestration.worker._agwmngr_headers", return_value={"Authorization": "Bearer x"}), \
             mock.patch("plane.orchestration.worker._agwmngr_base", return_value="http://mgr"):
            with self.assertRaises(AgentTurnError) as ctx:
                invoke_agent_node(
                    agent_definition_id="agent:t1:x", prompt="hi",
                    session_hint="s1", workspace_id=None, total_timeout=10)
            self.assertEqual(ctx.exception.code, "direct_binding_missing")
