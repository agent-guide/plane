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
import io
import json
import urllib.error
from unittest import mock

from plane.errors import REGISTRY

from django.test import SimpleTestCase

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
    """公共 mock 组合：AgentTurnClient 使用的 direct_call 连接/部署/凭据接口。"""
    patches = []
    for name, retval in _SETUP.items():
        p = mock.patch(name, return_value=retval)
        patches.append(p)
    return patches


class GatewayBranchTests(SimpleTestCase):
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


class Gateway401ReclaimTests(SimpleTestCase):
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

    def test_401_reclaim_fails_preserves_cause(self):
        """401 + 重领也失败 → **保留重领失败的真因**（不烧重试梯）。

        此前一律压成 gateway_credential_expired；2026-12-15 起上游的 HTTP 拒绝按
        设计 §六 归到专属码（409 未留存=unclaimed / 未验证=pending / 403=授权失效），
        只有传输层故障才是 unreachable（可重试）。"""
        err = urllib.error.HTTPError("url", 401, "Unauthorized", {}, None)
        # 响应体必须经构造函数的 fp 传入——HTTPError.read() 只读 fp，事后挂属性读不到
        reclaim_err = urllib.error.HTTPError(
            "url", 409, "Conflict", {}, io.BytesIO(b'{"error":"verified external credential required"}'))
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
        self.assertEqual(ctx.exception.code, "gateway_credential_pending")
        self.assertFalse(REGISTRY["gateway_credential_pending"].retryable)


class GatewaySetupErrorTests(SimpleTestCase):
    """部署/凭据解析失败。"""

    def test_deployment_not_found(self):
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="gateway"), \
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
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="gateway"):
            with self.assertRaises(AgentTurnError) as ctx:
                invoke_agent_node(
                    agent_definition_id="agent:t1:x", prompt="hi",
                    session_hint="s1", workspace_id=None, total_timeout=10)
            self.assertEqual(ctx.exception.code, "direct_binding_missing")


class ChatAndWorkerParityTests(SimpleTestCase):
    """会话路径与工作卡路径对同一故障必须给同一结果（2026-12-15）。

    背景：gateway 调用链在 chat.stream_agent_turn 与 worker.invoke_agent_node
    各有一份实现，三次修补（12-05 双模式 / 12-06 首跑死锁 / 12-09 先领后连）
    都是「两处同款修法、漏一处就不一致」。最典型的一次：worker 有「401 →
    重领一次再试」，会话路径没有——凭据改为跨工作区共享后，任一工作区触发
    轮换都会让其余工作区的会话拿到 401，没有重领就永久卡在「连接已过期」。
    本组把同一组故障分别灌进两个入口，断言行为一致。
    """

    def setUp(self):
        for name, retval in _SETUP.items():
            patcher = mock.patch(name, return_value=retval)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run_chat(self, opener):
        """驱动 stream_agent_turn，返回 (events, raised)。"""
        from plane.orchestration import chat as chat_mod
        patcher = mock.patch("plane.orchestration.agent_turn._local_opener")
        m = patcher.start()
        self.addCleanup(patcher.stop)
        m.open.side_effect = opener
        events, raised = [], None
        try:
            for ev in chat_mod.stream_agent_turn(agent_definition_id="agent:t1:analyst", prompt="hi",
                                                 session_hint="s1", workspace_id="ws-1"):
                events.append(ev)
        except AgentTurnError as exc:
            raised = exc
        return events, raised

    def _run_worker(self, opener):
        """驱动 invoke_agent_node，返回 (reply, raised)。"""
        patcher = mock.patch("plane.orchestration.worker._local_opener")
        m = patcher.start()
        self.addCleanup(patcher.stop)
        m.open.side_effect = opener
        reply, raised = "", None
        try:
            reply = invoke_agent_node(agent_definition_id="agent:t1:analyst", prompt="hi",
                                      session_hint="s1", workspace_id="ws-1", run_id="r1")
        except AgentTurnError as exc:
            raised = exc
        return reply, raised

    @staticmethod
    def _http_error(code: int):
        return urllib.error.HTTPError("u", code, "m", {}, None)

    def test_401_then_reclaim_recovers_in_both_paths(self):
        """首次 401 → 重领一次 → 重试成功：两条路径都恢复，且都恰好重领一次。"""
        def ok_stream():
            return _MockSSE(_sse(("delta", {"text": "好"}), ("done", {"stop_reason": "end_turn"})))

        def opener():
            calls = []
            def _open(req, timeout=0):
                calls.append(req)
                if len(calls) == 1:
                    raise self._http_error(401)
                return ok_stream()
            return _open

        with mock.patch("plane.orchestration.direct_call.claim_credential",
                        return_value="vk-fresh") as claim:
            _, chat_err = self._run_chat(opener())
            n_chat = claim.call_count
        self.assertIsNone(chat_err)
        self.assertEqual(n_chat, 2, "会话路径：首领 + 401 后重领，共 2 次")  # noqa: E501

        with mock.patch("plane.orchestration.direct_call.claim_credential",
                        return_value="vk-fresh") as claim:
            reply, worker_err = self._run_worker(opener())
            n_worker = claim.call_count
        self.assertIsNone(worker_err)
        self.assertEqual(reply, "好")
        self.assertEqual(n_worker, 2, "工作卡路径：首领 + 401 后重领，共 2 次")

        # 重领那一次必须带 force_refresh=True（换新钥匙，而不是把库里失效的那把再读一遍）
        self.assertEqual(sum(1 for c in claim.call_args_list if c.kwargs.get("force_refresh")), 1)

    def test_401_reclaim_failure_preserves_real_cause_in_both_paths(self):
        """401 且重领失败：**保留重领失败的真因**，两条路径一致。

        此前两条路径都把重领失败一律压成 gateway_credential_expired（「连接已
        过期，请联系管理员更新」）。那是误导：钥匙没留存、授权被撤、平台不可达
        是三件不同的事——尤其「不可达」本该重试，压成「过期」会白白烧掉一次
        自动重试的机会，还让管理员去做一件没用的事（2026-12-15）。
        """
        def opener():
            def _open(req, timeout=0):
                raise self._http_error(401)
            return _open

        cases = [
            # (重领失败的原因, 期望对外的码, 期望 retryable)
            (dc.DirectCallError("gateway_credential_unclaimed", "delivered but not retained"),
             "gateway_credential_unclaimed", False),
            (dc.DirectCallError("direct_binding_unauthorized", "binding revoked"),
             "direct_binding_unauthorized", False),
            (dc.DirectCallError("gateway_unreachable", "manager down"),
             "gateway_unreachable", True),
        ]
        for failure, expected, retryable in cases:
            with self.subTest(cause=failure.code):
                with mock.patch("plane.orchestration.direct_call.claim_credential", side_effect=failure):
                    _, chat_err = self._run_chat(opener())
                    _, worker_err = self._run_worker(opener())
                for label, err in (("chat", chat_err), ("worker", worker_err)):
                    self.assertIsNotNone(err, label)
                    self.assertEqual(err.code, expected, f"{label}: 真因被压扁了")
                    self.assertEqual(REGISTRY[err.code].retryable, retryable, label)

    def test_401_reclaim_rejected_again_reports_expired_in_both_paths(self):
        """重领成功但新钥匙也被网关拒（再 401）：这才是真的「过期/失效」。"""
        def opener():
            def _open(req, timeout=0):
                raise self._http_error(401)
            return _open

        with mock.patch("plane.orchestration.direct_call.claim_credential", return_value="vk-new"):
            _, chat_err = self._run_chat(opener())
            _, worker_err = self._run_worker(opener())
        for label, err in (("chat", chat_err), ("worker", worker_err)):
            self.assertEqual(err.code, "gateway_credential_expired", label)
            self.assertFalse(REGISTRY[err.code].retryable, label)

    def test_retry_after_reclaim_maps_its_own_status_in_both_paths(self):
        """重领成功后重试 turn 的拒绝，按它自己的状态码归因（不混进重领失败）。"""
        def opener(last_status):
            calls = []
            def _open(req, timeout=0):
                calls.append(req)
                raise self._http_error(401 if len(calls) == 1 else last_status)
            return _open

        cases = [(403, "gateway_route_forbidden", False), (429, "rate_limit", True),
                 (500, "gateway_server_error", True)]
        for status, expected, retryable in cases:
            with self.subTest(status=status):
                with mock.patch("plane.orchestration.direct_call.claim_credential", return_value="vk-new"):
                    _, chat_err = self._run_chat(opener(status))
                    _, worker_err = self._run_worker(opener(status))
                for label, err in (("chat", chat_err), ("worker", worker_err)):
                    self.assertEqual(err.code, expected, label)
                    self.assertEqual(REGISTRY[err.code].retryable, retryable, label)

    def test_non_401_gateway_rejections_are_identical(self):
        """非 401 的网关拒绝（403/429/5xx）：两条路径同码，且都不触发重领。"""
        cases = [(403, "gateway_route_forbidden"), (429, "rate_limit"), (500, "gateway_server_error")]
        for status, expected in cases:
            with self.subTest(status=status):
                def opener():
                    def _open(req, timeout=0):
                        raise self._http_error(status)
                    return _open
                with mock.patch("plane.orchestration.direct_call.claim_credential",
                                return_value="vk-test") as claim:
                    _, chat_err = self._run_chat(opener())
                    _, worker_err = self._run_worker(opener())
                self.assertEqual(chat_err.code, expected)
                self.assertEqual(worker_err.code, expected)
                # 发 turn 前的首领各 1 次是必要的；要断言的是没有被 401 触发的第 2 次
                self.assertFalse(any(c.kwargs.get("force_refresh") for c in claim.call_args_list),
                                 "非 401 不得触发重领")



class _SilentStream:
    """一直不出事件的流：close() 才放行（模拟看门狗断开已关闭的连接）。"""

    def __init__(self):
        import threading
        self.closed = threading.Event()

    def __iter__(self):
        # 阻塞直到 close，或给足超时上限防测试挂死
        self.closed.wait(timeout=30)
        return iter(())

    def close(self):
        self.closed.set()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class StopWatchdogTests(SimpleTestCase):
    """停机看门狗：数字员工长时间不出事件时，取消/跳过也能在几秒内把这一轮断开。"""

    def setUp(self):
        self.patches = _gateway_mocks()
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_watchdog_cancels_a_silent_turn_within_seconds(self):
        import time as _time
        stream = _SilentStream()
        opener = mock.patch("plane.orchestration.worker._local_opener")
        m = opener.start()
        self.addCleanup(opener.stop)
        m.open.return_value = stream

        # 第一次查询不该停，随后取消（模拟执行被取消）；看门狗每秒问一次
        calls = {"n": 0}

        def reason():
            calls["n"] += 1
            return "" if calls["n"] == 1 else "cancelled"

        started = _time.monotonic()
        with self.assertRaises(AgentTurnError):
            invoke_agent_node(
                agent_definition_id="agent:t1:x", prompt="hi",
                session_hint="s1", workspace_id="w1", total_timeout=30,
                stop_reason=reason)
        elapsed = _time.monotonic() - started
        self.assertTrue(stream.closed.is_set(), "看门狗必须断开连接（client.cancel → response.close）")
        self.assertLess(elapsed, 5, f"看门狗周期 1 秒，取消后应在 1–2 秒内停下（留调度余量），实际 {elapsed:.1f}s")
        self.assertGreaterEqual(calls["n"], 2, "看门狗应反复查询停机原因")
