# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""求助即停止点：提问登记成功后由系统结束本轮，答复只在新一轮进行。

2026-12-28 生产实证（IMP-55 陆运分支）：求助卡在登记成功的那一刻就可答复，而
数字员工登记后又跑了 41 秒才收尾。用户在这 41 秒里点了确认，旧轮把自己整份
旧留痕（含上一轮的求助记录）写回了新一轮，新一轮完成后被误判为「仍在等
答复」，业务数据已写入、流程却不收口。本文件锁住修复后的行为：

- 求助登记成功 → 系统断开并结束本轮，不等模型自觉；另有工具在执行时等它跑完；
- 登记失败（票据无效等）不停，模型照常走文字兜底；
- 本轮留痕按轮次号写回，旧轮迟到的写入进不了新一轮；
- 本轮结束落下封存标记，答复前等封存（有上限），封存写不进更新的轮次。
"""

import time
from unittest import mock

from django.test import Client, SimpleTestCase

from plane.orchestration import views, worker
from plane.orchestration.execution import on_agent_ask
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord

from .test_agent_ask import AgentAskTestBase

NODE = "analyze_0"
ASK = "request_human_input"


def _text(value):
    return [{"type": "content", "content": {"type": "text", "text": value}}]


def _tool(cid, name, phase, result="[ASK_REGISTERED:abc] 求助已登记"):
    """ACP 工具帧：pending=发起；completed=成功返回；failed=调用报错。"""
    title = f"agwmngr_package43_{name}"
    if phase == "start":
        return {"type": "tool_call", "data": {"sessionUpdate": "tool_call", "toolCallId": cid,
                                              "title": title, "status": "pending"}}
    return {"type": "tool_call", "data": {
        "sessionUpdate": "tool_call_update", "toolCallId": cid,
        "status": "completed" if phase == "end" else "failed", "content": _text(result),
    }}


class _FakeClient:
    def __init__(self, events):
        self._events = events
        self.cancel_calls = 0

    def events(self, prompt, session_hint, **kwargs):
        yield from self._events

    def cancel(self):
        self.cancel_calls += 1


def _run(events, **kwargs):
    client = _FakeClient(events)
    trace = []
    with mock.patch.object(worker, "AgentTurnClient", return_value=client):
        error = None
        try:
            worker.invoke_agent_node(
                agent_definition_id="agent:t1:analyst", prompt="p", session_hint="s",
                trace_sink=trace.append, workspace_id="ws", run_id="run", **kwargs)
        except worker.AskRegisteredStop as exc:
            error = exc
    return client, trace, error


class AskEndsTheRoundTests(SimpleTestCase):
    def test_a_registered_ask_ends_the_round_at_once(self):
        client, trace, error = _run([
            _tool("a1", ASK, "start"), _tool("a1", ASK, "end"),
            {"type": "delta", "text": "模型还在收尾"}, {"type": "done"},
        ], stop_on_ask=True)
        self.assertIsNotNone(error, "登记成功即由系统结束本轮")
        self.assertEqual(client.cancel_calls, 1, "断开连接，数字员工被停下")
        # 求助记录已经落进本轮留痕；登记之后的输出不再消费。
        self.assertEqual([e["s"] for e in trace if e.get("name") == ASK], ["start", "end"])
        self.assertFalse(any(e.get("s") == "start" and e.get("k") == "gen" and e.get("text") == "模型还在收尾"
                             for e in trace))

    def test_a_failed_ask_does_not_stop_the_round(self):
        reply = "NEED_INPUT: 请提供毛重"
        client, _trace, error = _run([
            _tool("a1", ASK, "start"), _tool("a1", ASK, "failed"),
            {"type": "delta", "text": reply}, {"type": "done"},
        ], stop_on_ask=True)
        self.assertIsNone(error, "登记失败不停：模型要走文字兜底再问一次")
        self.assertEqual(client.cancel_calls, 0)

    def test_an_ask_that_returned_an_error_as_its_result_does_not_stop_the_round(self):
        """有的运行时不报失败，只把错误当结果返回：没有登记标记，就不算登记成功。"""
        reply = "NEED_INPUT: 请提供毛重"
        client, _trace, error = _run([
            _tool("a1", ASK, "start"),
            _tool("a1", ASK, "end", result="Error: 票据无效或已过期，请按任务指令中的当前票据调用"),
            {"type": "delta", "text": reply}, {"type": "done"},
        ], stop_on_ask=True)
        self.assertIsNone(error)
        self.assertEqual(client.cancel_calls, 0)

    def test_the_round_waits_for_another_tool_still_running(self):
        client, trace, error = _run([
            _tool("w1", "apply_draft", "start"),
            _tool("a1", ASK, "start"), _tool("a1", ASK, "end"),
            {"type": "reasoning", "text": "还在等写入返回"},
            _tool("w1", "apply_draft", "end"),
        ], stop_on_ask=True)
        self.assertIsNotNone(error)
        self.assertEqual(client.cancel_calls, 1)
        names = [e.get("name") for e in trace if e.get("k") == "tool" and e.get("s") == "end"]
        self.assertEqual(names, [ASK, "apply_draft"], "提问登记后等写入跑完才停，不打断它")

    def test_turns_that_do_not_ask_people_are_left_alone(self):
        client, _trace, error = _run([
            _tool("a1", ASK, "start"), _tool("a1", ASK, "end"), {"type": "done"},
        ], stop_on_ask=False)
        self.assertIsNone(error)
        self.assertEqual(client.cancel_calls, 0)


class _AskRoundBase(AgentAskTestBase):
    def _ask_round(self, attempt=2):
        execution = self._running_execution()
        record = NodeRuntimeRecord.objects.create(
            execution=execution, node_key=NODE, status=NodeRuntimeRecord.Status.RUNNING, attempt=attempt)
        on_agent_ask(execution_id=execution.id, event_id=f"ask:{attempt}", node_ref=NODE,
                     question="请确认是否写入")
        record.status = NodeRuntimeRecord.Status.WAITING_HUMAN
        record.save(update_fields=["status"])
        return execution, record, BusinessApproval.objects.get(execution=execution, node_ref=NODE)

    def _answer(self, approval, reason="确认写入"):
        client = Client()
        client.force_login(self.owner)
        return client.post(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
                           {"decision": "approved", "reason": reason}, content_type="application/json")


class PlatformEndedAskRoundTests(_AskRoundBase):
    def test_the_round_is_sealed_without_retry_or_failure(self):
        execution, record, _approval = self._ask_round()
        with mock.patch.object(worker, "invoke_agent_node",
                               side_effect=worker.AskRegisteredStop("registered")) as invoke, \
                mock.patch.object(worker, "_internal_node_call") as internal:
            worker._agent_invoke_inner(execution_id=execution.id, node_key=NODE, attempt=2, human_answer=None)
        self.assertEqual(invoke.call_count, 1, "求助后不再为空回复补发一轮")
        internal.assert_not_called()
        record.refresh_from_db()
        self.assertEqual(record.status, NodeRuntimeRecord.Status.WAITING_HUMAN, "等答复，不是失败")
        self.assertEqual(record.result.get("askSealedAttempt"), 2)
        self.assertNotIn("error", record.result)

    def test_sealing_never_reaches_a_newer_round(self):
        _execution, record, _approval = self._ask_round()
        NodeRuntimeRecord.objects.filter(id=record.id).update(attempt=3, result={})
        worker._seal_ask_round(record.id, 2)
        record.refresh_from_db()
        self.assertEqual(record.result, {})


class AnswerStartsOnlyAfterSealingTests(_AskRoundBase):
    def test_an_answer_waits_for_the_round_to_be_sealed(self):
        _execution, record, approval = self._ask_round()
        started = time.monotonic()
        # 第一次等待期间，在跑的那一轮完成了封存。
        with mock.patch.object(views, "ASK_SEAL_WAIT_SECONDS", 2.0), \
                mock.patch("time.sleep", side_effect=lambda _s: worker._seal_ask_round(record.id, 2)) as sleep:
            response = self._answer(approval)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(sleep.call_count, 1, "封存一到就继续，不空等到上限")
        self.assertLess(time.monotonic() - started, 1.0)

    def test_a_sealed_round_is_answered_at_once(self):
        _execution, record, approval = self._ask_round()
        worker._seal_ask_round(record.id, 2)
        with mock.patch("time.sleep", side_effect=AssertionError("already sealed: nothing to wait for")):
            response = self._answer(approval)
        self.assertEqual(response.status_code, 200, response.content)

    def test_an_unsealed_round_is_still_answered_after_the_bound(self):
        """封存迟迟不到（部署前的旧卡、worker 中断）：等满上限后照常答复，不把人挡在外面。"""
        _execution, record, approval = self._ask_round()
        with mock.patch.object(views, "ASK_SEAL_WAIT_SECONDS", 0.3):
            started = time.monotonic()
            response = self._answer(approval)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        record.refresh_from_db()
        self.assertEqual(record.attempt, 3)


class StaleRoundCannotReachTheNewOneTests(_AskRoundBase):
    OLD_ROUND = [
        {"t": 1, "k": "gen", "s": "end", "text": "派车页清单已生成，请您确认。"},
        {"t": 2, "k": "tool", "s": "start", "name": ASK},
        {"t": 3, "k": "tool", "s": "end", "name": ASK, "out": "[ASK_REGISTERED:abc] 求助已登记"},
        {"t": 4, "k": "gen", "s": "end", "text": "等您确认后再写入。"},
    ]

    def _incident(self):
        """按 12-28 的时序：旧轮发问 → 用户答复开新一轮 → 旧轮把整份旧留痕写回。"""
        execution, record, approval = self._ask_round()
        NodeRuntimeRecord.objects.filter(id=record.id).update(trace=self.OLD_ROUND[:3])
        response = self._answer(approval)
        self.assertEqual(response.status_code, 200, response.content)
        worker._save_round_trace(record.id, 2, self.OLD_ROUND)
        record.refresh_from_db()
        return execution, record

    def test_late_writes_of_the_old_round_are_dropped(self):
        _execution, record = self._incident()
        self.assertEqual(record.trace, [], "新一轮的留痕是干净的")
        self.assertEqual(record.attempts[-1]["trace"], self.OLD_ROUND[:3], "旧轮答复前的留痕完整留在快照里")

    def test_the_new_round_then_finishes_normally(self):
        """修复前：新一轮留痕里带着旧轮的求助记录，被误判为仍在等答复，节点不收口。"""
        execution, record = self._incident()
        with mock.patch.object(worker, "invoke_agent_node", return_value="派车页数据已写入并回读验证"), \
                mock.patch.object(worker, "_internal_node_call") as internal:
            worker.handle_agent_invoke(execution_id=execution.id, node_key=NODE, attempt=3,
                                       human_answer="确认写入")
        self.assertIn(f"/nodes/{NODE}/finish/", str(internal.call_args))
        record.refresh_from_db()
        self.assertEqual(worker._ask_registered(record.trace), False)
        self.assertNotIn("askSealedAttempt", record.result, "这一轮没有求助，不会被当成在等答复")
