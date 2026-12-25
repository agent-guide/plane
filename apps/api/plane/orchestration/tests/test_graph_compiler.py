# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""graph_compiler 契约测试——黄金基准 + 逐错误码触发（移植语义锁定）。"""

from django.test import SimpleTestCase

from plane.orchestration.graph_compiler import compile_graph
from plane.orchestration.services import TeamDomainError

# 分支流程黄金样例：AI → 条件（两条带 label 出边）→ 人工确认 / 工具；含视图位
# 置、悬挂边、空选项——编译必须全部按规则处置
GOLDEN_GRAPH = {
    "version": 1,
    "nodes": [
        {"id": "start", "type": "agent", "position": {"x": 0, "y": 0},
         "data": {"name": "起草", "prompt": "起草方案", "expertId": "agent:t:writer", "timeoutSeconds": 300}},
        {"id": "confirm", "type": "human_confirm", "position": {"x": 0, "y": 2},
         "data": {"name": "人工确认", "approverUserId": "u1", "message": "确认发布？",
                  "options": [{"label": "通过", "value": "ok"}, {"label": "驳回", "value": "no", "terminal": True}]}},
        {"id": "call", "type": "tool", "position": {"x": 0, "y": 3},
         "data": {"name": "发布", "toolName": "deploy", "connection": "prod", "params": {"env": "test"}}},
    ],
    "edges": [
        {"source": "start", "target": "confirm", "label": "通过",
         "dispatch": {"mode": "single", "approverUserIds": ["u1"]}},
        {"source": "start", "target": "call", "label": "直接发布",
         "dispatch": {"mode": "single", "approverUserIds": ["u1"]}},
        {"source": "confirm", "target": "call"},
        {"source": "start", "target": "ghost"},  # 悬挂边 → 丢弃
    ],
}


class CompileGoldenTests(SimpleTestCase):
    def test_golden_definition(self):
        d = compile_graph(GOLDEN_GRAPH)
        by_key = {n["key"]: n for n in d["nodes"]}
        # 画布 id → slug_key（拓扑序后缀），position 不进 definition
        self.assertEqual([n["key"] for n in d["nodes"]], ["start_0", "confirm_1", "call_2"])
        self.assertNotIn("position", str(d))
        # 分派能力规范化到 Agent 源节点，不生成内部 condition。
        self.assertEqual(by_key["start_0"]["type"], "ai")
        self.assertEqual(by_key["start_0"]["expertId"], "agent:t:writer")
        self.assertEqual(by_key["start_0"]["timeoutSeconds"], 300)
        self.assertEqual(by_key["start_0"]["dispatch"]["mode"], "single")
        self.assertFalse(by_key["start_0"]["dispatch"]["byHuman"])
        self.assertNotIn("condition", str(d))
        # 人工节点：只保留处理人、提示与固定批准/驳回；旧自定义配置不进新定义。
        human = by_key["confirm_1"]
        self.assertEqual(human["approverUserIds"], ["u1"])
        self.assertNotIn("approverUserId", human)
        self.assertNotIn("options", human)
        self.assertNotIn("freeText", human)
        # 工具节点：toolName/connection/params
        tool = by_key["call_2"]
        self.assertEqual(tool["toolName"], "deploy")
        self.assertEqual(tool["params"], {"env": "test"})
        # 边：id 换 key、label 保留；悬挂边消失
        pairs = {(e["source"], e["target"]) for e in d["edges"]}
        self.assertEqual(len(d["edges"]), 3)
        self.assertIn(("start_0", "confirm_1"), pairs)
        self.assertIn(("confirm_1", "call_2"), pairs)

    def test_position_change_does_not_rehash(self):
        moved = {**GOLDEN_GRAPH, "nodes": [
            {**n, "position": {"x": 999, "y": 999}} for n in GOLDEN_GRAPH["nodes"]]}
        self.assertEqual(compile_graph(moved), compile_graph(GOLDEN_GRAPH))

    def test_unkeyed_fields_dropped_for_canonical_hash(self):
        # 未设置的可选字段不出现（None 键剔除）——保持规范形，等值定义哈希稳定
        d = compile_graph(GOLDEN_GRAPH)
        for node in d["nodes"]:
            self.assertNotIn("escalationUserId", node)
            if node["type"] != "human_approval":
                self.assertNotIn("freeText", node)
            if node["type"] != "tool":
                self.assertNotIn("params", node)


class CompileErrorTests(SimpleTestCase):
    def _expect(self, graph, code):
        with self.assertRaises(TeamDomainError) as c:
            compile_graph(graph)
        self.assertEqual(c.exception.code, code)

    def test_empty(self):
        self._expect({"nodes": [], "edges": []}, "workflow_empty")

    def test_cycle(self):
        self._expect({
            "nodes": [{"id": "a", "type": "agent", "data": {}}, {"id": "b", "type": "agent", "data": {}}],
            "edges": [{"source": "a", "target": "b"}, {"source": "b", "target": "a"}],
        }, "workflow_cycle")

    def test_self_loop(self):
        self._expect({
            "nodes": [{"id": "a", "type": "agent", "data": {}}],
            "edges": [{"source": "a", "target": "a"}],
        }, "workflow_cycle")

    def test_unknown_node_type(self):
        self._expect({"nodes": [{"id": "a", "type": "wat", "data": {}}], "edges": []},
                     "workflow_node_type_unknown")

    def test_public_condition_node_is_rejected(self):
        self._expect({
            "nodes": [{"id": "c", "type": "condition", "data": {}}], "edges": [],
        }, "workflow_node_type_unknown")

    def test_dispatch_needs_two_labelled_branches(self):
        base_nodes = [{"id": "s", "type": "agent", "data": {}},
                      {"id": "a", "type": "agent", "data": {}}, {"id": "b", "type": "agent", "data": {}}]
        dispatch = {"mode": "single", "approverUserIds": ["u1"]}
        self._expect({"nodes": base_nodes, "edges": [
            {"source": "s", "target": "a", "label": "唯一", "dispatch": dispatch},
        ]}, "workflow_graph_invalid")
        self._expect({"nodes": base_nodes, "edges": [
            {"source": "s", "target": "a", "label": "x", "dispatch": dispatch},
            {"source": "s", "target": "b", "dispatch": dispatch},
        ]}, "workflow_graph_invalid")

    def test_duplicate_branch_labels(self):
        dispatch = {"mode": "single", "approverUserIds": ["u1"]}
        self._expect({
            "nodes": [{"id": "s", "type": "agent", "data": {}},
                      {"id": "a", "type": "agent", "data": {}}, {"id": "b", "type": "agent", "data": {}}],
            "edges": [{"source": "s", "target": "a", "label": "同", "dispatch": dispatch},
                      {"source": "s", "target": "b", "label": "同", "dispatch": dispatch}],
        }, "workflow_graph_invalid")

    def test_bad_timeout_rejected(self):
        self._expect({"nodes": [{"id": "a", "type": "agent",
                                 "data": {"timeoutSeconds": 0}}], "edges": []},
                     "workflow_node_invalid")

    def test_legacy_free_text_is_not_compiled_into_new_versions(self):
        definition = compile_graph({"nodes": [{"id": "h", "type": "human_confirm",
                                               "data": {"freeText": True}}], "edges": []})
        self.assertNotIn("freeText", definition["nodes"][0])
    def test_dispatch_config_is_normalized_onto_source_node(self):
        graph = {
            "nodes": [
                {"id": "work", "type": "agent", "data": {"expertId": "agent:t:work"}},
                {"id": "a", "type": "human_confirm", "data": {}},
                {"id": "b", "type": "human_confirm", "data": {}},
            ],
            "edges": [
                {"source": "work", "target": "a", "label": "A", "dispatch": {"mode": "multiple", "prompt": "choose by document", "approverUserIds": ["u1"]}},
                {"source": "work", "target": "b", "label": "B", "dispatch": {"mode": "multiple", "prompt": "choose by document", "approverUserIds": ["u1"]}},
            ],
        }
        definition = compile_graph(graph)
        nodes = {n["key"]: n for n in definition["nodes"]}
        self.assertEqual(nodes["work_0"]["dispatch"]["mode"], "multiple")
        self.assertFalse(nodes["work_0"]["dispatch"]["byHuman"])
        self.assertTrue(nodes["work_0"]["dispatch"]["internalRouter"])
        self.assertNotIn("expertId", nodes["work_0"]["dispatch"])
        pairs = {(e["source"], e["target"], e.get("label")) for e in definition["edges"]}
        self.assertIn(("work_0", "a_1", "A"), pairs)
        self.assertIn(("work_0", "b_2", "B"), pairs)
        self.assertNotIn("condition", str(definition))

    def test_edge_dispatch_and_branch_descriptions_compile(self):
        dispatch = {"mode": "single"}
        definition = compile_graph({
            "nodes": [
                {"id": "start", "type": "human_confirm", "data": {"name": "提交"}},
                {"id": "a", "type": "human_confirm", "data": {"name": "甲"}},
                {"id": "b", "type": "human_confirm", "data": {"name": "乙"}},
            ],
            "edges": [
                {"source": "start", "target": "a", "label": "普通", "description": "常规材料", "dispatch": dispatch},
                {"source": "start", "target": "b", "label": "加急", "description": "紧急事项", "dispatch": dispatch},
            ],
        })
        route = next(n for n in definition["nodes"] if n.get("dispatch"))
        self.assertEqual(route["key"], "start_0")
        self.assertTrue(route["dispatch"]["byHuman"])
        self.assertEqual(route["dispatch"]["mode"], "single")
        self.assertNotIn("internalRouter", route["dispatch"])
        self.assertNotIn("expertId", route["dispatch"])
        self.assertNotIn("prompt", route["dispatch"])
        branches = {e["label"]: e.get("description") for e in definition["edges"] if e["source"] == route["key"]}
        self.assertEqual(branches, {"普通": "常规材料", "加急": "紧急事项"})

    def test_edge_dispatch_settings_must_be_consistent(self):
        self._expect({
            "nodes": [{"id": "s", "type": "agent", "data": {}},
                      {"id": "a", "type": "agent", "data": {}},
                      {"id": "b", "type": "agent", "data": {}}],
            "edges": [
                {"source": "s", "target": "a", "label": "A", "dispatch": {"mode": "single", "approverUserIds": ["u1"]}},
                {"source": "s", "target": "b", "label": "B",
                 "dispatch": {"mode": "multiple", "approverUserIds": ["u1"]}},
            ],
        }, "workflow_graph_invalid")

    def test_duplicate_edges_dedupe_or_reject_conflicts(self):
        graph = {"nodes": [{"id": "a", "type": "agent", "data": {}},
                           {"id": "b", "type": "agent", "data": {}}],
                 "edges": [{"id": "one", "source": "a", "target": "b"},
                           {"id": "two", "source": "a", "target": "b"}]}
        self.assertEqual(len(compile_graph(graph)["edges"]), 1)
        graph["edges"][1]["label"] = None
        self.assertEqual(len(compile_graph(graph)["edges"]), 1)
        graph["edges"][1]["label"] = ""
        self.assertEqual(len(compile_graph(graph)["edges"]), 1)
        graph["edges"][1]["label"] = "conflict"
        self._expect(graph, "workflow_graph_invalid")

    def test_disconnected_nodes_are_rejected(self):
        self._expect({
            "nodes": [{"id": "a", "type": "agent", "data": {}},
                      {"id": "b", "type": "agent", "data": {}}],
            "edges": [],
        }, "workflow_graph_invalid")

    def test_label_on_regular_parallel_edge_is_rejected(self):
        self._expect({
            "nodes": [{"id": "a", "type": "agent", "data": {}},
                      {"id": "b", "type": "agent", "data": {}}],
            "edges": [{"source": "a", "target": "b", "label": "not-a-condition"}],
        }, "workflow_graph_invalid")

    def test_multiple_selection_and_candidate_users_compile(self):
        graph = {
            "nodes": [
                {"id": "c", "type": "agent", "data": {"name": "c", "expertId": "agent:t:writer"}},
                {"id": "a", "type": "agent", "data": {"name": "a"}},
                {"id": "b", "type": "agent", "data": {"name": "b"}},
                {"id": "h", "type": "human_confirm", "data": {
                    "name": "h", "approverUserIds": ["u2", "u1", "u2"]}},
            ],
            "edges": [
                {"source": "c", "target": "a", "label": "A", "dispatch": {"mode": "multiple", "approverUserIds": ["u1"]}},
                {"source": "c", "target": "b", "label": "B", "dispatch": {"mode": "multiple", "approverUserIds": ["u1"]}},
                {"source": "a", "target": "h"}, {"source": "b", "target": "h"},
            ],
        }
        definition = compile_graph(graph)
        nodes = {n["key"]: n for n in definition["nodes"]}
        self.assertEqual(nodes["c_0"]["dispatch"]["mode"], "multiple")
        self.assertEqual(nodes["h_3"]["approverUserIds"], ["u2", "u1"])


class IssueStatePolicyCompileTests(SimpleTestCase):
    def _graph(self, mode=None):
        dispatch = {"mode": mode, "approverUserIds": ["u1"]} if mode else None
        edges = [{"source": "start", "target": "a"}, {"source": "start", "target": "b"}]
        if mode:
            edges = [{**edge, "label": edge["target"].upper(), "dispatch": dispatch} for edge in edges]
        return {
            "nodes": [
                {"id": "start", "type": "agent", "data": {"name": "start"}},
                {"id": "a", "type": "human_confirm", "data": {"name": "A", "issueStateId": "state-a"}},
                {"id": "b", "type": "agent", "data": {"name": "B", "waitingIssueStateId": "state-b"}},
            ],
            "edges": edges,
        }

    def test_status_fields_are_frozen_in_definition(self):
        definition = compile_graph({"nodes": [
            {"id": "a", "type": "agent", "data": {
                "issueStateId": "state-running", "waitingIssueStateId": "state-waiting",
                "failureIssueStateId": "state-failed"}},
        ], "edges": []})
        self.assertEqual(definition["nodes"][0]["issueStateId"], "state-running")
        self.assertEqual(definition["nodes"][0]["waitingIssueStateId"], "state-waiting")
        self.assertEqual(definition["nodes"][0]["failureIssueStateId"], "state-failed")

    def test_human_status_only_keeps_waiting_and_failure(self):
        definition = compile_graph({"nodes": [
            {"id": "review", "type": "human_confirm", "data": {
                "issueStateId": "state-enter", "waitingIssueStateId": "state-waiting",
                "failureIssueStateId": "state-failed"}},
        ], "edges": []})
        node = definition["nodes"][0]
        self.assertNotIn("issueStateId", node)
        self.assertEqual(node["waitingIssueStateId"], "state-waiting")
        self.assertEqual(node["failureIssueStateId"], "state-failed")

    def test_legacy_human_enter_state_becomes_waiting_state(self):
        definition = compile_graph({"nodes": [
            {"id": "review", "type": "human_confirm", "data": {"issueStateId": "legacy-waiting"}},
        ], "edges": []})
        node = definition["nodes"][0]
        self.assertNotIn("issueStateId", node)
        self.assertEqual(node["waitingIssueStateId"], "legacy-waiting")

    def test_parallel_status_writers_are_rejected(self):
        with self.assertRaisesRegex(TeamDomainError, "may run in parallel"):
            compile_graph(self._graph())

    def test_single_choice_status_writers_are_exclusive(self):
        definition = compile_graph(self._graph("single"))
        self.assertEqual(len([n for n in definition["nodes"] if n.get("issueStateId") or n.get("waitingIssueStateId")]), 2)

    def test_multiple_choice_status_writers_are_rejected(self):
        with self.assertRaisesRegex(TeamDomainError, "may run in parallel"):
            compile_graph(self._graph("multiple"))

    def test_ordered_status_writers_are_allowed(self):
        graph = self._graph()
        graph["edges"] = [{"source": "start", "target": "a"}, {"source": "a", "target": "b"}]
        self.assertEqual(len(compile_graph(graph)["nodes"]), 3)


class ExecutionContextTests(SimpleTestCase):
    """执行上下文组装与分支判定（等价旧 _prompt / workflow_branching）。"""

    def test_prompt_injects_task_and_prior_outputs(self):
        from plane.orchestration.execution_context import build_node_prompt

        class Issue:
            name = "上线报销系统"
            description_html = "<p>含审批流与</p><p>发票上传</p>"

        prompt = build_node_prompt(
            node={"key": "a_0", "name": "需求分析", "prompt": "整理需求"},
            issue=Issue(),
            prior_outputs=[{"node_key": "b_0", "output": "前置结论"}],
        )
        self.assertIn("任务标题：上线报销系统", prompt)
        self.assertIn("任务描述：含审批流与 发票上传", prompt)
        self.assertIn("前置节点 b_0 输出：前置结论", prompt)

    def test_structured_routing_facts_are_extracted_without_choosing(self):
        from plane.orchestration.execution_context import extract_routing_facts
        facts = extract_routing_facts(
            '{"gross_weight":"480 KGM","country_code":"cn","amount":1200} 总金额 USD 1,200.50；国家代码：US',
            ["加急", "普通"],
        )
        self.assertIn("gross_weight=480 KGM", facts)
        self.assertIn("country_code=cn", facts)
        self.assertIn("amount=1200", facts)
        self.assertIn("金额=USD 1,200.50", facts)
        self.assertIn("国家代码=US", facts)
        self.assertFalse(any(fact.startswith("chosen") for fact in facts))

    def test_match_branch_label_exact_then_containment(self):
        from plane.orchestration.execution_context import match_branch_label

        self.assertEqual(match_branch_label("「通过」", ["通过", "驳回"]), "通过")
        self.assertEqual(match_branch_label("我建议选择 直接发布", ["通过", "直接发布"]), "直接发布")
        self.assertIsNone(match_branch_label("都行", ["通过", "驳回"]))  # 未选不猜
        self.assertIsNone(match_branch_label("通过 驳回", ["通过", "驳回"]))  # 多匹配视为未选

    def test_pruned_nodes_by_choice(self):
        from plane.orchestration.execution_context import pruned_node_keys

        definition = {
            "nodes": [{"key": k, "type": "condition" if k == "c" else "ai"} for k in ("s", "c", "a", "b", "j")],
            "edges": [
                {"source": "s", "target": "c"},
                {"source": "c", "target": "a", "label": "左"},
                {"source": "c", "target": "b", "label": "右"},
                {"source": "a", "target": "j"},
                {"source": "b", "target": "j"},
            ],
        }
        self.assertEqual(pruned_node_keys(definition, {"c": "左"}), {"b"})
        self.assertEqual(pruned_node_keys(definition, {}), set())  # 未判定不剪
        self.assertEqual(pruned_node_keys(definition, {"c": "不存在"}), set())  # fail-open
