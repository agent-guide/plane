# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""defer 正式化（2026-12-10）测试：request_human_input 登记即返回、
本轮按 asked 收口、答复重跑注入上一轮进度。

- 哨兵判定 _ask_registered：成功调用才算，失败不算（走文本兜底），
  平台服务前缀容忍；
- 进度摘要 _previous_progress：叙述段 + 工具成败清单，供断点续做；
- 工具纪律段与 defer 语义一致（不再写「阻塞等待」）。
"""

from types import SimpleNamespace

from django.test import TestCase

from .test_agent_ask import AgentAskTestBase


class AskRegisteredTests(TestCase):
    def test_success_call_counts(self):
        from plane.orchestration.worker import _ask_registered
        self.assertTrue(_ask_registered([
            {"k": "tool", "s": "start", "name": "request_human_input", "input": "{}"},
            {"k": "tool", "s": "end", "name": "request_human_input",
             "out": "[ASK_REGISTERED:abc] 求助已登记"},
        ]))

    def test_platform_prefix_tolerated(self):
        from plane.orchestration.worker import _ask_registered
        self.assertTrue(_ask_registered([
            {"k": "tool", "s": "end", "name": "agwmngr_package43_request_human_input",
             "out": "[ASK_REGISTERED:abc] 求助已登记"},
        ]))

    def test_failed_call_does_not_count(self):
        from plane.orchestration.worker import _ask_registered
        self.assertFalse(_ask_registered([
            {"k": "tool", "s": "end", "name": "agwmngr_package43_request_human_input",
             "status": "failed", "error": "票据无效或已过期"},
        ]))

    def test_absent_and_other_tools_do_not_count(self):
        from plane.orchestration.worker import _ask_registered
        self.assertFalse(_ask_registered([]))
        self.assertFalse(_ask_registered([
            {"k": "tool", "s": "end", "name": "request_supplements", "out": '{"hasNew": false}'},
        ]))


class PreviousProgressTests(TestCase):
    def test_narrations_and_tool_outcomes(self):
        from plane.orchestration.worker import _previous_progress
        record = SimpleNamespace(attempts=[{
            "attempt": 1,
            "trace": [
                {"k": "gen", "s": "end", "text": "任务单已创建，"},
                {"k": "tool", "s": "end", "name": "agwmngr_package37_create_work_order", "out": "{}"},
                {"k": "gen", "s": "end", "text": "补录时字段对不上，向你求助。"},
                {"k": "tool", "s": "end", "name": "agwmngr_package37_add_bizdata",
                 "status": "failed", "error": "字段名未匹配"},
                {"k": "tool", "s": "end", "name": "agwmngr_package43_request_human_input",
                 "out": "[ASK_REGISTERED:abc] 求助已登记"},
            ],
        }])
        text = _previous_progress(record)
        self.assertIn("任务单已创建，", text)
        self.assertIn("补录时字段对不上", text)
        self.assertIn("create_work_order", text)
        self.assertIn("add_bizdata（未成功）", text)
        self.assertIn("request_human_input", text)

    def test_empty_when_no_attempts(self):
        from plane.orchestration.worker import _previous_progress
        self.assertEqual(_previous_progress(SimpleNamespace(attempts=[])), "")
        self.assertEqual(_previous_progress(None), "")

    def test_non_dict_entries_skipped(self):
        from plane.orchestration.worker import _previous_progress
        record = SimpleNamespace(attempts=[{"trace": ["junk", {"k": "gen", "s": "start"}]}])
        self.assertEqual(_previous_progress(record), "")


class AskProtocolRuleTests(TestCase):
    """求助协议单一事实源（ask_protocol）：三处引用共用，语义对齐。"""

    def test_tool_first_rule_variants(self):
        from plane.orchestration import ask_protocol
        with_ticket = ask_protocol.tool_first_rule("abc123")
        self.assertIn("必须调用 request_human_input 工具", with_ticket)
        self.assertIn("ticket=abc123", with_ticket)
        self.assertIn("立即返回", with_ticket)
        generic = ask_protocol.TOOL_FIRST_RULE
        self.assertIn("ticket 见任务指令", generic)

    def test_no_legacy_need_input_teaching(self):
        """旧「必须再次以 NEED_INPUT 提问」不得回归；兜底仅限工具报错。"""
        from plane.orchestration import ask_protocol
        merged = (ask_protocol.TOOL_FIRST_RULE + ask_protocol.FALLBACK_RULE
                  + ask_protocol.RERUN_VERIFY_RULE)
        self.assertNotIn("必须再次以 NEED_INPUT", merged)
        self.assertIn("仅当", ask_protocol.FALLBACK_RULE)
        self.assertIn("工具调用报错", ask_protocol.FALLBACK_RULE)


class BasePromptAlignmentTests(AgentAskTestBase):
    """基础任务说明（execution_context）引用协议模块，不再自写 NEED_INPUT 教学。"""

    def test_build_node_prompt_uses_protocol(self):
        from plane.orchestration.execution_context import build_node_prompt, frozen_definition
        ex = self._running_execution()
        node = next(n for n in (frozen_definition(ex).get("nodes") or []) if n.get("expertId"))
        prompt = build_node_prompt(node=node, issue=ex.issue, prior_outputs=[])
        self.assertIn("request_human_input 工具", prompt)
        self.assertIn("仅当 request_human_input 工具调用报错时", prompt)
        self.assertNotIn("在末尾独占一行输出 NEED_INPUT 提问后立即停止", prompt)


class DisciplineTextTests(AgentAskTestBase):
    """纪律段与 defer 语义一致：不再误导模型原地等待。

    纪律段签发真实票据（PlatformToolGrant 外键指向执行），复用求助测试
    的画布基建造一条 running 执行。
    """

    def test_defer_semantics(self):
        from plane.orchestration.worker import _platform_tools_discipline
        ex = self._running_execution()
        text = _platform_tools_discipline(execution_id=str(ex.id), node_key="analyze_0")
        self.assertIn("request_human_input", text)
        self.assertIn("立即返回", text)
        self.assertNotIn("阻塞等待", text)
        self.assertIn("ticket=", text)
        # 与协议模块同源：工具优先 + 报错才兜底
        self.assertIn("必须调用 request_human_input 工具", text)
        self.assertIn("仅当 request_human_input 工具调用报错时", text)
