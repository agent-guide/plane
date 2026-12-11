# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.test import TestCase


"""trace_rules 单测——前端 agent-turn-trace.ts 的 Python 对应版行为锁定。

用例与前端 agent-turn-trace.test.ts 的 narrationPlan 场景一一对应，
两侧规则变更须同步（文件头注释）。
"""


def _gen(text: str, clock: dict) -> list[dict]:
    clock["t"] += 1
    start = {"t": clock["t"], "k": "gen", "s": "start", "text": ""}
    clock["t"] += 1
    end = {"t": clock["t"], "k": "gen", "s": "end", "text": text}
    return [start, end]


def _tool(name: str, clock: dict, out: str = '{"ok":true}') -> list[dict]:
    clock["t"] += 1
    start = {"t": clock["t"], "k": "tool", "s": "start", "name": name, "input": "{}"}
    clock["t"] += 1
    end = {"t": clock["t"], "k": "tool", "s": "end", "name": name, "out": out}
    return [start, end]


class TestPairTraceSegments(TestCase):
    def test_prefix_stripped(self):
        from plane.orchestration.trace_rules import pair_trace_segments
        c = {"t": 0}
        segs = pair_trace_segments(
            _tool("agwmngr_package37_add_bizdata", c)
            + _tool("agwmngr_service3_customs_dict", c)
            + _tool("request_supplements", c))
        assert [s["name"] for s in segs] == ["add_bizdata", "customs_dict", "request_supplements"]

    def test_fifo_fallback_for_summary_end_title(self):
        from plane.orchestration.trace_rules import pair_trace_segments
        c = {"t": 0}
        trace = _tool("read", c)[:-1]  # start 未闭合
        trace.append({"t": 99, "k": "tool", "s": "end", "name": "a.txt", "out": "a.txt"})
        segs = pair_trace_segments(trace)
        assert len(segs) == 1 and segs[0]["name"] == "read" and segs[0]["out"] == "a.txt"

    def test_dup_start_deduped(self):
        from plane.orchestration.trace_rules import pair_trace_segments
        c = {"t": 0}
        start = {"t": 1, "k": "tool", "s": "start", "name": "read"}
        segs = pair_trace_segments([start, dict(start), *_tool("read", {"t": 1})[1:]])
        assert len(segs) == 1

    def test_non_dict_entries_skipped(self):
        from plane.orchestration.trace_rules import pair_trace_segments
        assert pair_trace_segments(["junk", None]) == []


class TestNarrationConclusion(TestCase):
    # 与前端 finishedRound 场景一致：5 段叙述 + 1 段结论
    NARRATION = [
        "我先创建任务单，再查业务协同链条，然后按页签补录数据。",
        "任务单已创建，接下来查询业务协同链条。",
        "业务协同链条已经查到，现在补录操作页签，也就是货代部。",
        "字段名对不上，我先查看操作页签有哪些可填字段。",
        "补录成功，现在读回核验操作页签数据。",
    ]
    CONCLUSION = "【业务协同链条（按顺序）】\n1. 客服部\n2. 货代部"

    def _trace(self) -> list[dict]:
        c = {"t": 0}
        trace: list[dict] = []
        for i, text in enumerate(self.NARRATION):
            trace += _gen(text, c)
            if i < 4:  # 叙述间穿插工具（第 4 段叙述后直接是结论段）
                trace += _tool(f"tool_{i}", c)
        trace += _gen(self.CONCLUSION, c)
        return trace

    def test_conclusion_extracted_no_loss(self):
        from plane.orchestration.trace_rules import narration_conclusion
        output = "".join(self.NARRATION) + self.CONCLUSION
        assert narration_conclusion(self._trace(), output) == self.CONCLUSION

    def test_mismatch_returns_full_text(self):
        from plane.orchestration.trace_rules import narration_conclusion
        assert narration_conclusion(self._trace(), "被人改过的正文") == "被人改过的正文"

    def test_empty_output_returns_empty(self):
        from plane.orchestration.trace_rules import narration_conclusion
        assert narration_conclusion(self._trace(), "") == ""
        assert narration_conclusion(self._trace(), None) == ""

    def test_single_gen_is_conclusion(self):
        from plane.orchestration.trace_rules import narration_conclusion
        c = {"t": 0}
        trace = _gen("仅一句结论", c)
        assert narration_conclusion(trace, "仅一句结论") == "仅一句结论"

    def test_no_trace_returns_full(self):
        from plane.orchestration.trace_rules import narration_conclusion
        assert narration_conclusion([], "正文") == "正文"
        assert narration_conclusion(None, "正文") == "正文"
