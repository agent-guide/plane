# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""AgentTurnClient 的传输与生命周期边界测试（纯 mock，不访问 ORM）。"""

import json
import threading
import time
import urllib.error
from unittest import mock

from django.test import SimpleTestCase

from plane.orchestration import direct_call as dc
from plane.orchestration.agent_turn import AgentTurnClient, AgentTurnError


class _Response:
    def __init__(self, lines=(), body=b"{}"):
        self.lines = list(lines)
        self.body = body
        self.close_count = 0

    def __iter__(self):
        return iter(self.lines)

    def read(self):
        return self.body

    def close(self):
        self.close_count += 1

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _SilentResponse(_Response):
    def __init__(self):
        super().__init__()
        self.closed = threading.Event()

    def __iter__(self):
        self.closed.wait(5)
        return iter(())

    def close(self):
        super().close()
        self.closed.set()


def _sse(*events):
    lines = []
    for kind, payload in events:
        lines.append(f"event: {kind}\n".encode())
        lines.append(f"data: {json.dumps(payload)}\n\n".encode())
    return lines


_CONN = mock.MagicMock(base_url="http://mgr", tenant_id="t1", token="token")
_INFO = dc.DirectConnection(base_url="http://gw", route_path="/agents/a1",
                            binding_id="b1", application_id="app1", expires_at=0.0)


class AgentTurnClientTests(SimpleTestCase):
    def setUp(self):
        self.patches = [
            mock.patch("plane.orchestration.direct_call.call_mode", return_value="gateway"),
            mock.patch("plane.orchestration.direct_call.resolve_connection_safe", return_value=_CONN),
            mock.patch("plane.orchestration.direct_call.resolve_deployment", return_value=("dep-1", "builtin")),
            mock.patch("plane.orchestration.direct_call.claim_credential", return_value="vk-old"),
            mock.patch("plane.orchestration.direct_call.connection_info", return_value=_INFO),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def _client(self, response, **kwargs):
        opener = mock.MagicMock()
        opener.open.return_value = response
        client = AgentTurnClient(agent_definition_id="agent:t1:a", workspace_id="ws-1",
                                 opener=opener, log_context="test-turn", **kwargs)
        return client, opener

    def test_normalized_events_and_clean_done_do_not_cancel(self):
        response = _Response(_sse(
            ("reasoning", {"text": "想"}),
            ("tool_call", {"data": {"name": "read_url", "output": "ok"}}),
            ("delta", {"text": "答"}),
            ("done", {"data": {"stop_reason": "end_turn"}}),
        ))
        client, _ = self._client(response)
        events = list(client.events("hi", "s1"))
        self.assertEqual([e["type"] for e in events],
                         ["reasoning", "tool_call", "delta", "done"])
        self.assertEqual(events[-1]["stopReason"], "end_turn")
        self.assertEqual(response.close_count, 0)

    def test_early_generator_close_cancels_gateway_response(self):
        response = _Response(_sse(("delta", {"text": "partial"})))
        client, _ = self._client(response)
        stream = client.events("hi", "s1")
        self.assertEqual(next(stream)["type"], "delta")
        stream.close()
        self.assertEqual(response.close_count, 1)
        client.cancel()  # 幂等：调用方再次取消不得重复 close
        self.assertEqual(response.close_count, 1)

    def test_error_event_cancels_once_and_preserves_nested_detail(self):
        response = _Response(_sse(("error", {
            "data": {"error_type": "backend_timeout", "message": "provider timed out"}})))
        client, _ = self._client(response)
        with self.assertRaises(AgentTurnError) as ctx:
            list(client.events("hi", "s1"))
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertIn("provider timed out", str(ctx.exception.detail))
        self.assertEqual(response.close_count, 1)

    def test_eof_without_done_is_completion_not_cancellation(self):
        response = _Response(_sse(("delta", {"text": "完整"})))
        client, _ = self._client(response)
        events = list(client.events("hi", "s1"))
        self.assertEqual(events, [{"type": "delta", "text": "完整"}, {"type": "done"}])
        self.assertEqual(response.close_count, 0)

    def test_waiting_for_human_exempts_both_watchdogs(self):
        response = _Response(_sse(("delta", {"text": "已提问"}), ("done", {"data": {}})))
        client, _ = self._client(response)
        with mock.patch("plane.orchestration.agent_turn.time.monotonic",
                        side_effect=[0.0, 100.0, 100.0, 100.0, 100.0, 100.0]):
            events = list(client.events("hi", "s1", idle_timeout=1, total_timeout=1,
                                        is_waiting=lambda: True))
        self.assertEqual(events[-1]["type"], "done")

    def test_resume_after_long_wait_excludes_wait_from_both_budgets(self):
        """人工答复后恢复：等待区间不得再触发 idle/total 超时。"""
        response = _Response(_sse(
            ("delta", {"text": "question"}),
            ("delta", {"text": "answer"}),
            ("done", {"data": {}}),
        ))
        client, _ = self._client(response)
        clock = mock.Mock()
        clock.now = 0.0
        waiting = {"value": True}
        with mock.patch("plane.orchestration.agent_turn.time.monotonic", side_effect=lambda: clock.now):
            stream = client.events("hi", "s1", idle_timeout=1, total_timeout=1,
                                   is_waiting=lambda: waiting["value"])
            self.assertEqual(next(stream)["text"], "question")
            # 审批等待 100 秒后收到下一条事件；恢复时不应把等待计入预算。
            waiting["value"] = False
            clock.now = 100.0
            self.assertEqual(next(stream)["text"], "answer")
            self.assertEqual(next(stream)["type"], "done")

    def test_idle_timeout_cancels(self):
        response = _Response(_sse(("delta", {"text": "late"})))
        client, _ = self._client(response)
        with mock.patch("plane.orchestration.agent_turn.time.monotonic", side_effect=[0.0, 100.0]):
            with self.assertRaises(AgentTurnError) as ctx:
                list(client.events("hi", "s1", idle_timeout=1))
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertEqual(response.close_count, 1)

    def test_idle_deadline_fires_while_transport_read_is_silent(self):
        response = _SilentResponse()
        client, _ = self._client(response)
        started = time.monotonic()
        with self.assertRaises(AgentTurnError) as ctx:
            list(client.events("hi", "s1", idle_timeout=0.05, total_timeout=10))
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertIn("idle timeout", str(ctx.exception))
        self.assertEqual(response.close_count, 1)

    def test_401_reclaim_reuses_resolved_connection_and_refreshes_bearer(self):
        response = _Response(_sse(("done", {"data": {}})))
        client, opener = self._client(response)
        opener.open.side_effect = [urllib.error.HTTPError("u", 401, "m", {}, None), response]
        with mock.patch("plane.orchestration.direct_call.reclaim_after_401",
                        return_value="vk-new") as reclaim:
            events = list(client.events("hi", "s1"))
        self.assertEqual(events[-1]["type"], "done")
        args = reclaim.call_args.args
        self.assertIs(args[0](), _CONN)
        self.assertEqual(args[1:], ("ws-1", "dep-1", "b1"))
        retry_request = opener.open.call_args_list[1].args[0]
        self.assertEqual(retry_request.headers["Authorization"], "Bearer vk-new")
        dc.resolve_connection_safe.assert_called_once_with("ws-1")

    def test_missing_workspace_fails_before_any_network(self):
        opener = mock.MagicMock()
        client = AgentTurnClient(agent_definition_id="agent:t1:a", workspace_id=None, opener=opener)
        with self.assertRaises(AgentTurnError) as ctx:
            list(client.events("hi", "s1"))
        self.assertEqual(ctx.exception.code, "direct_binding_missing")
        opener.open.assert_not_called()

    def test_proxy_open_failure_cancels_created_invocation(self):
        """turn POST 已发出后断连：已创建的 invocation 必须 DELETE 取消。"""
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="agwmngr"):
            opener = mock.MagicMock()

            def open_side_effect(request, timeout=0):
                if request.get_method() == "DELETE":
                    return _Response(body=b'{"status":"cancellation_requested"}')
                if request.full_url.endswith("/invocations"):
                    return _Response(body=b'{"id":"inv-open-failure"}')
                raise OSError("connection lost after dispatch")

            opener.open.side_effect = open_side_effect
            client = AgentTurnClient(agent_definition_id="agent:t1:a", workspace_id="ws-1", opener=opener)
            with self.assertRaises(AgentTurnError):
                list(client.events("hi", "s1"))
        delete_urls = [call.args[0].full_url for call in opener.open.call_args_list
                       if call.args[0].get_method() == "DELETE"]
        self.assertEqual(delete_urls,
                         ["http://mgr/api/platform/v1/tenants/t1/invocations/inv-open-failure/turn"])

    def test_gateway_open_socket_timeout_is_timeout(self):
        response = _Response()
        client, opener = self._client(response)
        opener.open.side_effect = TimeoutError("open timed out")
        with self.assertRaises(AgentTurnError) as ctx:
            list(client.events("hi", "s1"))
        self.assertEqual(ctx.exception.code, "timeout")

    def test_socket_read_timeout_is_timeout_and_cancels(self):
        class _TimeoutResponse(_Response):
            def __iter__(self):
                raise TimeoutError("socket read timed out")

        response = _TimeoutResponse()
        client, _ = self._client(response)
        with self.assertRaises(AgentTurnError) as ctx:
            list(client.events("hi", "s1"))
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertEqual(response.close_count, 1)

    def test_proxy_non_object_invocation_is_contract_error(self):
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="agwmngr"):
            response = _Response(body=b"[]")
            client, _ = self._client(response)
            with self.assertRaises(AgentTurnError) as ctx:
                list(client.events("hi", "s1"))
        self.assertEqual(ctx.exception.code, "connection_contract_mismatch")

    def test_proxy_early_close_uses_delete_cancellation(self):
        with mock.patch("plane.orchestration.direct_call.call_mode", return_value="agwmngr"):
            turn_response = _Response(_sse(("delta", {"text": "partial"})))
            opener = mock.MagicMock()

            def open_side_effect(request, timeout=0):
                if request.get_method() == "DELETE":
                    return _Response(body=b'{"status":"cancellation_requested"}')
                if request.full_url.endswith("/invocations"):
                    return _Response(body=b'{"id":"inv-1"}')
                return turn_response

            opener.open.side_effect = open_side_effect
            client = AgentTurnClient(agent_definition_id="agent:t1:a", workspace_id="ws-1", opener=opener)
            stream = client.events("hi", "s1")
            next(stream)
            stream.close()
        delete_urls = [call.args[0].full_url for call in opener.open.call_args_list
                       if call.args[0].get_method() == "DELETE"]
        self.assertEqual(delete_urls, ["http://mgr/api/platform/v1/tenants/t1/invocations/inv-1/turn"])
