# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""按 12-28 出事的时序重放：登记后立刻答复，而数字员工还在继续跑。

用本地 HTTP 服务按网关协议推事件流，代替真实的数字员工和网关；Plane 这一侧
全是真实代码——真实的事件解析与连接客户端（真 HTTP 连接、真断连）、真实的
worker 收口与留痕入库、真实的答复接口和数据库。只把「工具调用去登记求助」
这一步换成直接调登记函数（真实工具是经 HTTP 调它）。

TransactionTestCase（真实提交）：worker 在子线程里跑，服务端线程也要读到同一条
执行记录，TestCase 的未提交事务会让它们互相看不见。
"""

import json
import os
import select
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TransactionTestCase

from plane.db.models.issue import Issue
from plane.db.models.project import Project, ProjectMember
from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.orchestration import direct_call, services, worker, workflows
from plane.orchestration import views
from plane.orchestration.execution import on_agent_ask, start_execution
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord, WorkflowDefinition

from .canvas import CANVAS_SINGLE

NODE = "analyze_0"
ASK = "request_human_input"
# 数字员工登记求助后还在跑、但不出声的时间。可调大验证对端长时间安静的情况。
TAIL_SECONDS = float(os.environ.get("ASK_REPLAY_TAIL_SECONDS", "3"))


def _sse(handler, event_type, data):
    handler.wfile.write(f"event: {event_type}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
    handler.wfile.flush()


def _tool_frame(cid, title, status):
    return {"sessionUpdate": "tool_call" if status == "pending" else "tool_call_update",
            "toolCallId": cid, "title": title, "status": status}


class _ScriptedAgent(BaseHTTPRequestHandler):
    """代替数字员工：每次 turn 按队列里的脚本推事件流。"""

    protocol_version = "HTTP/1.0"

    def log_message(self, *_args):
        return

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.server.scripts.pop(0)(self)
            self.server.completed += 1
        except OSError as exc:
            # Plane 断开了连接：真实链路里网关据此给数字员工发原生取消。
            self.server.disconnected += 1
            self.server.write_errors.append(repr(exc))


class _StreamReplayBase(TransactionTestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedAgent)
        self.server.scripts = []
        self.server.disconnected = 0
        self.server.completed = 0
        self.server.spoke_at = None
        self.server.write_errors = []
        self.server.notes = []
        self.server.started_at = time.monotonic()
        self.server.register = lambda: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

        User = get_user_model()
        owner = User.objects.create_user(email="replay@test.io", username="replay")
        ws = Workspace.objects.create(name="重放", slug="ask-replay", owner=owner)
        WorkspaceMember.objects.create(workspace=ws, member=owner, role=20)
        project = Project.objects.create(name="rp", identifier="ASKREPLAY", workspace=ws, created_by=owner)
        ProjectMember.objects.create(workspace=ws, project=project, member=owner, role=20, is_active=True)
        team = services.create_team(workspace_id=ws.id, user_id=owner.id, is_admin=True, name="重放团队")
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="human", role="dev", user_ref=owner.id)
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="agent", role="analyst",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=team, user_id=owner.id, is_admin=True)
        wf = WorkflowDefinition.objects.create(project=project, name="重放流程", created_by=owner)
        workflows.update_draft(workflow=wf, user_id=owner.id, draft=CANVAS_SINGLE)
        workflows.save_draft_version(workflow=wf, user_id=owner.id)
        published = workflows.finish_publish(
            version=workflows.start_publish(workflow=wf, user_id=owner.id), engine_deploy_ref={"dag": "x"})
        issue = Issue.objects.create(project=project, name="重放工作项", created_by=owner)
        binding = services.bind_project(project=project, team=team, user_id=owner.id, is_admin=True,
                                        workflow_version=published)
        self.execution = start_execution(issue=issue, binding=binding, user_id=owner.id)
        self.execution.business_status = "running"
        self.execution.save(update_fields=["business_status"])
        NodeRuntimeRecord.objects.create(
            execution=self.execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING, attempt=1)
        self.client = Client()
        self.client.force_login(owner)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _patches(self):
        """让真实的 AgentTurnClient 连到本地脚本服务，而不是网关。"""
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        info = direct_call.DirectConnection(base_url=base, route_path="/agents/a1", binding_id="b1",
                                            application_id="app1", expires_at=0.0)
        conn = mock.MagicMock(base_url=base, tenant_id="t1", token="app-token")
        return [
            mock.patch.object(direct_call, "call_mode", return_value="gateway"),
            mock.patch.object(direct_call, "resolve_connection_safe", return_value=conn),
            mock.patch.object(direct_call, "resolve_deployment", return_value=("dep:1", "acp")),
            mock.patch.object(direct_call, "claim_credential", return_value="vk-test"),
            mock.patch.object(direct_call, "connection_info", return_value=info),
        ]

    def _run_patches(self, patches, action):
        for patch in patches:
            patch.start()
        try:
            return action()
        finally:
            for patch in reversed(patches):
                patch.stop()

    def _finishes(self, handler):
        _sse(handler, "delta", {"text": "派车页数据已写入并回读验证。"})
        _sse(handler, "done", {"data": {"stop_reason": "end_turn"}})


class IncidentReplayTests(_StreamReplayBase):
    """出事时序：求助登记成功 → 用户马上点确认 → 数字员工还在继续跑。"""

    def _asks_then_keeps_running(self, handler):
        """数字员工这一轮：思考 → 调求助工具（登记成功）→ 又跑了很久才收尾。"""
        _sse(handler, "reasoning", {"text": "我先整理派车页清单。"})
        _sse(handler, "tool_call", {"data": _tool_frame("a1", f"agwmngr_package43_{ASK}", "pending")})
        # 真实工具在这一步经 HTTP 调 Plane 登记求助；登记一成功确认卡就可答复。
        self.server.register()
        _sse(handler, "tool_call", {"data": {
            **_tool_frame("a1", f"agwmngr_package43_{ASK}", "completed"),
            "content": [{"type": "content", "content": {"type": "text", "text": "[ASK_REGISTERED:abc] 求助已登记"}}]}})
        # 生产实证：登记后它又跑了 41 秒。这里它还在跑，但一个字节都不出。
        # 真实链路里网关在客户端断开时给数字员工发原生取消——靠的是读到连接结束，
        # 不是等下一次写失败；脚本也照此判断。
        deadline = time.monotonic() + TAIL_SECONDS
        while time.monotonic() < deadline:
            readable, _, _ = select.select([handler.connection], [], [], 0.1)
            if readable:
                data = handler.connection.recv(1)
                self.server.notes.append((round(time.monotonic() - self.server.started_at, 2), repr(data)))
                if not data:
                    raise ConnectionResetError("Plane 已断开连接，数字员工被停下")
        _sse(handler, "reasoning", {"text": "还在想要不要补一句"})
        _sse(handler, "delta", {"text": "已生成派车页待确认清单。"})
        _sse(handler, "done", {"data": {"stop_reason": "end_turn"}})

    def test_answer_during_the_agents_tail_does_not_break_the_next_round(self):
        execution_id = str(self.execution.id)

        def register():
            on_agent_ask(execution_id=execution_id, event_id="asktool:abc", node_ref=NODE,
                         question="请确认是否写入派车页", free_text=True)
            BusinessApproval.objects.filter(execution_id=execution_id, node_ref=NODE).update(in_turn=True)

        self.server.register = register
        self.server.scripts = [self._asks_then_keeps_running, self._finishes]
        outcome, sealed = {}, {}
        real_seal = worker._seal_ask_round

        def sealing(record_id, attempt):
            sealed["at"] = time.monotonic()
            return real_seal(record_id, attempt)

        def run_ask_round():
            try:
                worker._agent_invoke_inner(execution_id=execution_id, node_key=NODE, attempt=1, human_answer=None)
            except Exception as exc:  # noqa: BLE001 —— 交给主线程断言
                outcome["error"] = exc

        def answer_as_soon_as_the_card_appears():
            with mock.patch.object(worker, "_internal_node_call"), \
                    mock.patch.object(worker, "_seal_ask_round", side_effect=sealing), \
                    mock.patch.object(views, "ASK_SEAL_WAIT_SECONDS", 2.0):
                started = time.monotonic()
                round_thread = threading.Thread(target=run_ask_round, daemon=True)
                round_thread.start()
                # 用户：确认卡一出现就点确认（生产上是 9 秒后，这里更早）。
                deadline = started + 5
                while not BusinessApproval.objects.filter(execution_id=execution_id, node_ref=NODE).exists():
                    self.assertLess(time.monotonic(), deadline, "求助没有登记")
                    time.sleep(0.01)
                card_seen = time.monotonic()
                approval_id = BusinessApproval.objects.get(execution_id=execution_id, node_ref=NODE).id
                response = self.client.post(
                    f"/api/workspaces/ask-replay/agent-teams/approvals/{approval_id}/",
                    {"decision": "approved", "reason": "确认写入"}, content_type="application/json")
                answered = time.monotonic()
                round_thread.join(timeout=8)
                return response, card_seen, answered, time.monotonic() - started, not round_thread.is_alive()

        response, card_seen, answered, elapsed, round_ended = self._run_patches(
            self._patches(), answer_as_soon_as_the_card_appears)
        if os.environ.get("ASK_REPLAY_TIMING"):
            print(f"ASK_REPLAY 登记成功→封存 {sealed.get('at', 0) - card_seen:.2f}s，"
                  f"点确认→受理 {answered - card_seen:.2f}s，全程 {elapsed:.2f}s")

        self.assertNotIn("error", outcome, outcome.get("error"))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(round_ended, "发出求助的那一轮已经结束")
        self.assertLess(elapsed, TAIL_SECONDS, "数字员工没有把登记后的那段时间跑完")
        self.assertIsNotNone(sealed.get("at"))
        self.assertLessEqual(sealed["at"], answered, "答复开新一轮之前，旧一轮已经封存")

        # 数字员工（经网关）在连接断开的那一刻被停下：登记后它本来还要跑 TAIL_SECONDS。
        deadline = time.monotonic() + 2
        while self.server.disconnected == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(
            self.server.disconnected, 1,
            f"Plane 主动断开了连接 errors={self.server.write_errors} notes={self.server.notes[:4]}")
        self.assertEqual(self.server.completed, 0, "那一轮没有自己跑完")

        # 登记的那一轮停在「等待答复」，不是失败；答复后记录已经进入新一轮。
        record = NodeRuntimeRecord.objects.get(execution_id=execution_id, node_key=NODE)
        self.assertEqual(record.attempts[-1]["status"], "waiting_human")
        self.assertNotIn("error", record.attempts[-1])
        self.assertEqual(record.attempt, 2)
        self.assertEqual(record.trace, [], "旧一轮没有把留痕写进新一轮")

        # 新一轮：干净地开始，正常收口。
        def run_new_round():
            with mock.patch.object(worker, "_internal_node_call") as internal:
                worker.handle_agent_invoke(execution_id=execution_id, node_key=NODE, attempt=2,
                                           human_answer="确认写入")
                return internal
        internal = self._run_patches(self._patches(), run_new_round)
        self.assertIn(f"/nodes/{NODE}/finish/", str(internal.call_args), "新一轮完成后节点收口")
        self.assertEqual((self.server.disconnected, self.server.completed), (1, 1), "新一轮正常结束")
        record.refresh_from_db()
        self.assertNotIn("askSealedAttempt", record.result, "新一轮没有求助，不会被当成在等答复")


class DisconnectDoesNotWaitForTheAgentTests(_StreamReplayBase):
    """只关响应时，读线程阻塞着等下一条事件，关闭要等对端下一次输出才完成。"""

    def test_disconnect_returns_at_once_while_the_agent_is_silent(self):
        def quiet_then_finish(handler):
            _sse(handler, "reasoning", {"text": "开始思考"})
            self.server.spoke_at = time.monotonic()
            deadline = self.server.spoke_at + 2.5  # 数字员工安静地想：一个字节都不出
            while time.monotonic() < deadline:
                readable, _, _ = select.select([handler.connection], [], [], 0.05)
                if readable and not handler.connection.recv(1):
                    self.server.fin_noticed_at = time.monotonic()
                    raise ConnectionResetError("Plane 已断开连接")
            _sse(handler, "done", {"data": {"stop_reason": "end_turn"}})

        self.server.scripts = [quiet_then_finish]

        def cancel_while_reading():
            client = worker.AgentTurnClient(agent_definition_id="agent:t1:analyst", workspace_id="ws",
                                             log_context="disconnect-test")

            def read():
                for _event in client.events("p", "s", idle_timeout=60, total_timeout=120):
                    pass

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            deadline = time.monotonic() + 5
            while self.server.spoke_at is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertIsNotNone(self.server.spoke_at, "数字员工已开始输出")
            time.sleep(0.3)  # 读线程已经阻塞在等下一条
            started = time.monotonic()
            client.cancel()
            cancel_took = time.monotonic() - started
            reader.join(timeout=3)
            return cancel_took, reader.is_alive()

        self.server.fin_noticed_at = None
        cancel_took, reader_alive = self._run_patches(self._patches(), cancel_while_reading)
        deadline = time.monotonic() + 2
        while self.server.fin_noticed_at is None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertLess(cancel_took, 0.5, f"断开不应等对端下一次输出，实际 {cancel_took:.2f}s")
        self.assertIsNotNone(self.server.fin_noticed_at, "对端没看到连接断开：数字员工没有被停下")
        self.assertLess(self.server.fin_noticed_at - self.server.spoke_at, 2.5,
                        "数字员工还在安静地想的时候连接就已经断开，不是等它开口")
        self.assertFalse(reader_alive, "读线程立刻结束")
