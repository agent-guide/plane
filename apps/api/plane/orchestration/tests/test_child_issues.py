# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行绑定子卡（issue-workflow-status-design §8.2）：逐条验收用例。"""
from unittest import mock

from django.test import Client, SimpleTestCase, TestCase

from plane.db.models import Issue, Project, ProjectMember, State, Workspace, WorkspaceMember
from .canvas import CANVAS_SINGLE


def branch_graph(*, approver=None, custom=None, waiting=None):
    """一条分支两个步骤、另一条一个步骤：

    entry ─┬ provide（人工，起点，设了看板状态）→ confirm（人工，没设状态）┬ summary
           └ other（数字员工，起点）                                    ┘
    """
    data = {"name": "provide", "message": "please provide", "childIssue": True}
    if custom:
        data["issueStateId"] = str(custom.id)
    if waiting:
        data["waitingIssueStateId"] = str(waiting.id)
    return {"version": 1, "nodes": [
        {"id": "entry", "type": "agent", "position": {"x": 100, "y": 0},
         "data": {"name": "entry", "prompt": "intake", "expertId": "agent:t1:analyst"}},
        {"id": "provide", "type": "human_confirm", "position": {"x": 0, "y": 100}, "data": data},
        {"id": "confirm", "type": "human_confirm", "position": {"x": 0, "y": 200},
         "data": {"name": "confirm", "message": "confirm it",
                  "approverUserIds": [str(approver.id)] if approver else []}},
        {"id": "other", "type": "agent", "position": {"x": 200, "y": 100},
         "data": {"name": "other", "prompt": "do the other", "expertId": "agent:t1:analyst", "childIssue": True}},
        {"id": "summary", "type": "agent", "position": {"x": 100, "y": 300},
         "data": {"name": "summary", "prompt": "wrap up", "expertId": "agent:t1:analyst"}},
    ], "edges": [
        {"id": "e1", "source": "entry", "target": "provide"},
        {"id": "e2", "source": "entry", "target": "other"},
        {"id": "e3", "source": "provide", "target": "confirm"},
        {"id": "e4", "source": "confirm", "target": "summary"},
        {"id": "e5", "source": "other", "target": "summary"},
    ]}


class ChildIssueCompileTests(SimpleTestCase):
    def compile(self, graph):
        from plane.orchestration.graph_compiler import compile_graph
        return compile_graph(graph)

    def test_a_switch_marks_where_a_card_starts_and_covers_the_rest_of_its_branch(self):
        from plane.orchestration.child_scopes import child_cards
        definition = self.compile(branch_graph())
        nodes = {node["key"]: node for node in definition["nodes"]}
        self.assertTrue(nodes["provide_1"]["childIssue"])
        self.assertTrue(nodes["other_2"]["childIssue"])
        self.assertNotIn("childIssue", nodes["confirm_3"], "the later step needs no switch of its own")
        cards = child_cards(definition)
        self.assertEqual(cards.steps, {"provide_1": ["provide_1", "confirm_3"], "other_2": ["other_2"]})
        self.assertEqual(cards.owner["confirm_3"], "provide_1")
        self.assertNotIn("summary_4", cards.owner, "the join belongs to the main card")

    def test_steps_after_the_join_and_serial_steps_have_no_child_card(self):
        from plane.orchestration.child_scopes import child_cards
        graph = branch_graph()
        # A switch left on the join step (it stopped being a branch step) is dropped.
        graph["nodes"][4]["data"]["childIssue"] = True
        cards = child_cards(self.compile(graph))
        self.assertNotIn("summary_4", cards.steps)
        serial = {"nodes": [{"id": "solo", "type": "human_confirm", "position": {"x": 0, "y": 0},
                            "data": {"name": "solo", "childIssue": True}}], "edges": []}
        definition = self.compile(serial)
        self.assertNotIn("childIssue", definition["nodes"][0])
        self.assertEqual(child_cards(definition).steps, {})

    def test_a_switch_in_the_middle_of_a_branch_starts_a_second_card(self):
        from plane.orchestration.child_scopes import child_cards
        graph = branch_graph()
        graph["nodes"][2]["data"]["childIssue"] = True
        cards = child_cards(self.compile(graph))
        self.assertEqual(cards.steps, {"provide_1": ["provide_1"], "confirm_3": ["confirm_3"], "other_2": ["other_2"]})

    def test_a_nested_branch_without_a_switch_belongs_to_the_outer_card(self):
        from plane.orchestration.child_scopes import child_cards
        graph = branch_graph()
        graph["nodes"][2]["data"]["childIssue"] = True
        graph["nodes"].append({"id": "split", "type": "agent", "position": {"x": 0, "y": 250},
                               "data": {"name": "split", "prompt": "s", "expertId": "agent:t1:analyst"}})
        graph["nodes"].append({"id": "sub", "type": "agent", "position": {"x": -100, "y": 300},
                               "data": {"name": "sub", "prompt": "s", "expertId": "agent:t1:analyst"}})
        # confirm → split → {sub → summary, summary}; the card of "confirm" stops at this join.
        graph["nodes"].append({"id": "tail", "type": "agent", "position": {"x": 50, "y": 350},
                               "data": {"name": "tail", "prompt": "t", "expertId": "agent:t1:analyst"}})
        graph["edges"] = [
            {"id": "e1", "source": "entry", "target": "provide"}, {"id": "e2", "source": "entry", "target": "other"},
            {"id": "e3", "source": "provide", "target": "confirm"}, {"id": "e3b", "source": "other", "target": "summary"},
            {"id": "e3c", "source": "confirm", "target": "split"}, {"id": "e3d", "source": "split", "target": "sub"},
            {"id": "e3e", "source": "split", "target": "tail"}, {"id": "e3f", "source": "sub", "target": "tail"},
            {"id": "e3g", "source": "tail", "target": "summary"},
        ]
        cards = child_cards(self.compile(graph))
        key = {node["name"]: node["key"] for node in self.compile(graph)["nodes"]}
        self.assertEqual(cards.owner[key["tail"]], key["confirm"], "past the small join the work is the outer card's again")
        self.assertEqual(cards.owner[key["sub"]], key["confirm"])
        self.assertNotIn(key["summary"], cards.owner)

    def test_internal_steps_cannot_create_a_child_card(self):
        graph = branch_graph()
        graph["nodes"][3]["type"] = "tool"
        graph["nodes"][3]["data"] = {"name": "tool", "toolName": "t", "childIssue": True}
        from plane.orchestration.services import TeamDomainError
        with self.assertRaises(TeamDomainError):
            self.compile(graph)

    def test_untouched_definitions_keep_their_shape(self):
        definition = self.compile(dict(CANVAS_SINGLE))
        self.assertNotIn("childIssue", definition["nodes"][0])


class BranchStatusWriterTests(SimpleTestCase):
    """发布校验：并行范围里设了看板状态的步骤必须属于一张子工作项。"""

    def test_a_branch_step_with_a_status_needs_a_child_card_and_all_are_listed(self):
        from plane.orchestration.graph_compiler import compile_graph
        from plane.orchestration.services import TeamDomainError
        graph = branch_graph()
        # Neither branch starts a card, but both set the work item status.
        graph["nodes"][1]["data"].pop("childIssue")
        graph["nodes"][3]["data"].pop("childIssue")
        graph["nodes"][2]["data"]["issueStateId"] = "state-a"
        graph["nodes"][3]["data"]["issueStateId"] = "state-b"
        with self.assertRaises(TeamDomainError) as caught:
            compile_graph(graph)
        self.assertEqual(caught.exception.code, "workflow_graph_invalid")
        self.assertNotIn("provide", caught.exception.message, "a step with no Status of its own is fine")
        self.assertIn("confirm", caught.exception.message)
        self.assertIn("other", caught.exception.message)

    def test_a_status_on_a_later_branch_step_lands_on_its_branch_card(self):
        from plane.orchestration.graph_compiler import compile_graph
        graph = branch_graph()
        graph["nodes"][2]["data"]["issueStateId"] = "state-a"
        nodes = {node["key"]: node for node in compile_graph(graph)["nodes"]}
        self.assertEqual(nodes["confirm_3"]["waitingIssueStateId"], "state-a")
        self.assertNotIn("issueStateId", nodes["confirm_3"])


class ChildTitleTextTests(SimpleTestCase):
    def test_generated_extra_is_single_line_short_and_free_of_prefixes(self):
        from plane.orchestration.child_titles import clean_generated_extra
        self.assertEqual(clean_generated_extra("补充信息：「SEAF-20261229-0002」\n解释",
                                               parent="任务单29", branch="客服部-提供货代数据"), "SEAF-20261229-0002")
        self.assertEqual(clean_generated_extra("   \n", parent="p", branch="b"), "")
        self.assertEqual(clean_generated_extra("客服部-提供货代数据", parent="p", branch="客服部-提供货代数据"), "")
        self.assertEqual(clean_generated_extra("任" * 21, parent="p", branch="b"), "任" * 19 + "…", "超长截断但保留信息")
        self.assertEqual(clean_generated_extra("a｜b", parent="p", branch="b"), "a b", "分隔符不进第三段")

    def test_title_is_parent_branch_and_optional_extra(self):
        from plane.orchestration.child_issues import compose_child_title
        self.assertEqual(compose_child_title(parent_title="任务单29", branch_label="客服部-提供货代数据"),
                         "任务单29｜客服部-提供货代数据")
        self.assertEqual(compose_child_title(parent_title="任务单29", branch_label="客服部-提供货代数据",
                                             custom="SEAF-20261229-0002"),
                         "任务单29｜客服部-提供货代数据｜SEAF-20261229-0002")
        self.assertEqual(compose_child_title(parent_title="任务单29", node_name="客服部-提供货代数据"),
                         "任务单29｜客服部-提供货代数据", "没配分支标签时用起点步骤名")
        self.assertEqual(compose_child_title(parent_title="", branch_label="分支", custom="补充"), "分支｜补充")

    def test_deterministic_extra_always_gives_a_third_segment(self):
        from plane.orchestration.child_issues import deterministic_child_extra
        self.assertEqual(deterministic_child_extra(branch_description="按客户确认口径补录。其余略", step_work="x"), "按客户确认口径补录。")
        self.assertEqual(deterministic_child_extra(step_work="核对发票与合同。再核对装箱单"), "核对发票与合同。")
        self.assertEqual(deterministic_child_extra(step_work="长" * 40), "长" * 19 + "…")
        self.assertEqual(deterministic_child_extra(parent_description="<p>父任务说明首句。第二句</p>"), "父任务说明首句。")
        self.assertEqual(deterministic_child_extra(), "常规事项")

    def test_third_segment_never_repeats_parent_or_branch(self):
        from plane.orchestration.child_issues import deterministic_child_extra, is_redundant_extra
        from plane.orchestration.child_titles import clean_generated_extra
        # 12-29 用户实证：第三段把首步工作抄了一遍，与分支名重复
        self.assertTrue(is_redundant_extra("提供货代数据", branch="客服部-提供货代数据"))
        self.assertTrue(is_redundant_extra("请提供货代数据", branch="客服部-提供货代数据"))
        self.assertTrue(is_redundant_extra("任务单37", parent_title="任务单37", branch="b") if False else
                        is_redundant_extra("任务单37", parent="任务单37", branch="b"))
        self.assertFalse(is_redundant_extra("SEAF-20261229-0002", branch="客服部-提供货代数据"))
        self.assertFalse(is_redundant_extra("核对发票与合同差额", branch="客服部-提供货代数据"))
        # 首步工作重复 → 落到父任务说明里的业务内容，不再重复第二段
        landed = deterministic_child_extra(step_work="提供货代数据", parent_description="<p>运单 WB-2026-1201，品名机械配件。</p>",
                                           parent_title="任务单37", branch="客服部-提供货代数据")
        self.assertTrue(landed.startswith("运单 WB-2026-1201"), landed)
        self.assertNotEqual(landed, "提供货代数据")
        # 全部重复 → 通用兜底，也绝不复读第二段
        self.assertEqual(deterministic_child_extra(step_work="提供货代数据", parent_title="任务单37",
                                                   branch="客服部-提供货代数据"), "常规事项")
        # AI 给了近乎复读的第三段：拒收
        self.assertEqual(clean_generated_extra("提供货代数据", parent="任务单37", branch="客服部-提供货代数据"), "")

    def test_long_titles_keep_the_branch_visible(self):
        from plane.orchestration.child_issues import CHILD_TITLE_MAX, compose_child_title
        title = compose_child_title(parent_title="长" * 120, branch_label="分支节点")
        self.assertEqual(len(title), CHILD_TITLE_MAX)
        self.assertTrue(title.endswith("｜分支节点"), "父标题先被截断，分支节点完整")
        title = compose_child_title(parent_title="父", branch_label="分支节点", custom="补" * 60)
        self.assertEqual(title, "父｜分支节点｜" + "补" * 19 + "…", "第三段截断但始终保留")
        title = compose_child_title(parent_title="父", branch_label="支" * 100, custom="补充")
        self.assertLessEqual(len(title), CHILD_TITLE_MAX)
        self.assertIn("支" * 39 + "…", title, "分支节点最多 40 字")
        self.assertTrue(title.endswith("｜补充"))


class ChildIssueTests(TestCase):
    def setUp(self):
        from plane.orchestration import services, workflows
        from plane.orchestration.models import WorkflowDefinition
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(email="child-cards@test.io", username="child-cards")
        self.workspace = Workspace.objects.create(name="child cards", slug="child-cards", owner=user)
        self.project = Project.objects.create(
            name="child cards", identifier="CHILDC", workspace=self.workspace, created_by=user)
        # A project that uses runtime role Statuses: every role is assigned, so
        # default projections resolve to a known Status instead of a group guess.
        for index, (name, group, role) in enumerate([
            ("Backlog", "backlog", "queued"), ("In Progress", "started", "running"),
            ("Waiting Confirmation", "started", "waiting_human"), ("Done", "completed", "completed"),
            ("Failed", "cancelled", "failed"), ("Cancelled", "cancelled", "cancelled"),
        ]):
            State.objects.create(
                project=self.project, workspace=self.workspace, name=name, color="#42526E",
                group=group, sequence=30000 + index, external_id=role, external_source="experts-runtime")
        self.running = State.objects.get(project=self.project, external_id="running")
        self.done = State.objects.get(project=self.project, external_id="completed")
        self.cancelled = State.objects.get(project=self.project, external_id="cancelled")
        self.custom = State.objects.create(
            project=self.project, workspace=self.workspace, name="Dept review", color="#123456",
            group="started", sequence=36000)
        self.waiting = State.objects.create(
            project=self.project, workspace=self.workspace, name="Waiting dept", color="#123456",
            group="started", sequence=35000)
        team = services.create_team(
            workspace_id=self.workspace.id, user_id=user.id, is_admin=True, name="child cards")
        services.add_member(team=team, user_id=user.id, is_admin=True, kind="human", role="owner", user_ref=user.id)
        services.add_member(team=team, user_id=user.id, is_admin=True, kind="agent", role="worker",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=team, user_id=user.id, is_admin=True)
        workflow = WorkflowDefinition.objects.create(project=self.project, name="child", created_by=user)
        workflows.update_draft(workflow=workflow, user_id=user.id,
                               draft=branch_graph(approver=user, custom=self.custom, waiting=self.waiting))
        workflows.save_draft_version(workflow=workflow, user_id=user.id)
        self.version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=user.id), engine_deploy_ref={})
        self.issue = Issue.objects.create(project=self.project, name="trade order", created_by=user)
        self.binding = services.bind_project(
            project=self.project, team=team, user_id=user.id, is_admin=True, workflow_version=self.version)
        self.user = user
        WorkspaceMember.objects.create(workspace=self.workspace, member=user, role=20)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=user, role=20, is_active=True)
        self.client = Client()
        self.client.force_login(user)

    def start(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        self.step(execution, "provide_1", "running", event="provide-start")
        return execution

    def step(self, execution, node_key, status, event="step"):
        """The engine reports a step as started / waiting / finished / failed."""
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        record, _created = NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=node_key)
        record.status = status
        record.save(update_fields=["status"])
        refresh_execution_status(execution, event_id=f"{event}-{node_key}")
        return record

    def handoff(self, execution, node_ref="provide_1"):
        from plane.orchestration.execution import on_human_handoff
        return on_human_handoff(execution_id=execution.id, event_id=f"handoff-{node_ref}", member=None, node_ref=node_ref)

    def child(self, execution, start="provide_1"):
        from plane.orchestration.models import ExecutionIssueLink
        return ExecutionIssueLink.objects.select_related("issue", "execution").get(execution=execution, node_key=start)

    def children(self):
        from plane.orchestration.models import ExecutionIssueLink
        return ExecutionIssueLink.objects.select_related("issue")

    def handoff_confirm(self, execution):
        """The first step is done; the later step of the same branch now waits for a person."""
        self.step(execution, "provide_1", "success")
        return self.handoff(execution, node_ref="confirm_3")

    # 起点步骤开始：同一事务内创建一张真实子卡，标题取起点步骤，创建者是系统账号
    def test_step_start_creates_one_real_child_card(self):
        from plane.orchestration.models import WorkItemExecution
        execution = self.start()
        link = self.child(execution)
        child = link.issue
        self.assertEqual(child.parent_id, self.issue.id)
        self.assertEqual(child.project_id, self.project.id)
        self.assertEqual(child.name, "trade order｜provide｜please provide")
        self.assertTrue(child.created_by.is_bot)
        self.assertEqual(link.initiated_by_id, self.user.id)
        self.assertEqual(self.children().count(), 1)
        # 人工起点在确认单生成前使用默认执行中；自定义状态从等待确认开始。
        self.assertEqual(child.state_id, self.running.id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.running.id)
        self.assertFalse(WorkItemExecution.objects.filter(issue=child).exists(), "no second run is started")

    def test_branch_label_is_the_initial_child_title(self):
        self.version.definition["edges"][0]["label"] = "部门资料补录"
        self.version.save(update_fields=["definition"])
        execution = self.start()
        self.assertEqual(self.child(execution).issue.name, "trade order｜部门资料补录｜please provide")

    def test_long_branch_label_is_bounded_by_display_limit(self):
        self.version.definition["edges"][0]["label"] = "长" * 300
        self.version.save(update_fields=["definition"])
        execution = self.start()
        name = self.child(execution).issue.name
        self.assertLessEqual(len(name), 80)
        self.assertIn("长" * 39 + "…", name, "分支节点截到 40 字")
        self.assertTrue(name.startswith("trade order｜"), "父标题完整保留")
        self.assertTrue(name.endswith("｜please provide"), "第三段始终保留")

    def test_ai_extra_runs_once_and_appends_the_third_segment(self):
        from unittest.mock import patch
        from plane.orchestration.child_titles import handle_child_title
        from plane.orchestration.tests.conftest import DEFERRED
        execution = self.start()
        link = self.child(execution)
        self.assertEqual(DEFERRED[f"child_title:{link.id}"][0], "orchestration.child_title")
        self.assertEqual(DEFERRED[f"child_title:{link.id}"][2], "orchestration:child-title")
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="SEAF-20261229-0002\n补充说明") as invoke:
            handle_child_title(
                link_id=str(link.id), execution_id=str(execution.id), expected_title="trade order｜provide｜please provide")
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.name, "trade order｜provide｜SEAF-20261229-0002")
        self.assertIn("trade order", invoke.call_args.kwargs["prompt"])

    def test_ai_extra_never_overwrites_user_rename_or_falls_back_on_failure(self):
        from unittest.mock import patch
        from plane.orchestration.child_titles import handle_child_title
        execution = self.start()
        link = self.child(execution)
        link.issue.name = "用户修改后的标题"
        link.issue.save(update_fields=["name"])
        with patch("plane.orchestration.worker.invoke_agent_node") as invoke:
            handle_child_title(
                link_id=str(link.id), execution_id=str(execution.id), expected_title="trade order｜provide｜please provide")
        invoke.assert_not_called()
        link.issue.name = "trade order｜provide｜please provide"
        link.issue.save(update_fields=["name"])
        with patch("plane.orchestration.worker.invoke_agent_node", side_effect=RuntimeError("model down")):
            with self.assertRaises(RuntimeError):
                handle_child_title(
                    link_id=str(link.id), execution_id=str(execution.id), expected_title="trade order｜provide｜please provide")
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.name, "trade order｜provide｜please provide")

    def test_ai_extra_empty_response_is_a_visible_task_failure(self):
        from unittest.mock import patch
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.child_titles import handle_child_title
        execution = self.start()
        link = self.child(execution)
        with patch("plane.orchestration.worker.invoke_agent_node", return_value=""), \
             self.assertLogs("plane.orchestration.child_titles", level="ERROR") as logs:
            with self.assertRaises(AgentTurnError) as raised:
                handle_child_title(
                    link_id=str(link.id), execution_id=str(execution.id), expected_title="trade order｜provide｜please provide")
        self.assertEqual(raised.exception.code, "empty_reply")
        self.assertIn("响应为空", "\n".join(logs.output))
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.name, "trade order｜provide｜please provide")

    def test_real_model_failure_keeps_all_three_segments(self):
        """不 mock 模型调用：AI 归纳任务真实加载执行、组装提示词、向部署端发起调用，
        以真实失败收场（本机无此部署）。三段标题必须原样保留，失败照常抛出可见。"""
        from plane.orchestration.child_titles import handle_child_title
        execution = self.start()
        link = self.child(execution)
        expected = link.issue.name
        self.assertEqual(len(expected.split("｜")), 3, "建卡即三段")
        with self.assertLogs("plane.orchestration.child_titles", level="ERROR") as logs:
            with self.assertRaises(Exception):
                handle_child_title(
                    link_id=str(link.id), execution_id=str(execution.id), expected_title=expected)
        self.assertIn("保留确定性归纳", "\n".join(logs.output))
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.name, expected, "真实失败时三段标题一个字都不变")

    def test_ai_extra_rejected_keeps_title_and_logs_the_reply(self):
        """AI 复读被拒：标题保持三段确定性归纳，原话进日志，不改成两段。"""
        from unittest.mock import patch
        from plane.orchestration.child_titles import handle_child_title
        execution = self.start()
        link = self.child(execution)
        expected = link.issue.name
        with patch("plane.orchestration.worker.invoke_agent_node", return_value="provide"), \
             self.assertLogs("plane.orchestration.child_titles", level="WARNING") as logs:
            handle_child_title(link_id=str(link.id), execution_id=str(execution.id), expected_title=expected)
        self.assertIn("原话", "\n".join(logs.output))
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.name, expected)
        self.assertEqual(len(expected.split("｜")), 3)

    def test_a_later_step_of_the_branch_stays_on_the_same_card(self):
        """§8.2：后面的步骤不用再开开关，归这张子工作项；状态和负责人跟当前步骤。"""
        execution = self.start()
        self.step(execution, "provide_1", "success")
        intermediate = self.child(execution).issue
        intermediate.refresh_from_db()
        self.assertEqual(intermediate.state_id, self.running.id,
                         "首步完成、后续步骤尚未开始时只是步骤交接，子卡不得提前完成")
        self.step(execution, "confirm_3", "running")
        self.assertEqual(self.children().count(), 1, "one card for the whole branch")
        card = self.child(execution).issue
        card.refresh_from_db()
        self.assertEqual(card.name, "trade order｜provide｜please provide", "the title is set once, when the card is created")
        self.assertEqual(card.state_id, self.running.id, "人工后续步骤未配置状态时保持默认执行中")
        self.handoff(execution, node_ref="confirm_3")
        card.refresh_from_db()
        waiting = State.objects.get(project=self.project, external_id="waiting_human")
        self.assertEqual(card.state_id, waiting.id, "waiting is always shown, with or without a configured Status")
        self.assertEqual(list(card.assignees.values_list("id", flat=True)), [self.user.id])

        # List and detail agree on a card whose branch is still running.
        detail = self.client.get(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{card.id}/").json()
        self.assertTrue(detail["execution_active"] and detail["execution_waiting"] and detail["execution_waiting_for_user"])
        self.assertEqual(detail["execution_managed"]["stepName"], "confirm")

    def test_returning_work_upstream_puts_the_child_card_back_in_the_queue(self):
        """工作被退回到子卡范围之前：名下步骤重置为待执行，子卡立刻回到待处理；
        上游重做、步骤重新开跑后回到执行中，做完再完成。"""
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self.start()
        self.handoff_confirm(execution)
        card = self.child(execution).issue
        backlog = State.objects.get(project=self.project, external_id="queued")
        # 退回：范围内的步骤被重置为待执行，上游重新开跑。
        NodeRuntimeRecord.objects.filter(
            execution=execution, node_key__in=["provide_1", "confirm_3"]).update(status="pending")
        refresh_execution_status(execution, event_id="returned-upstream")
        card.refresh_from_db()
        self.assertEqual(card.state_id, backlog.id, "上游重做期间不能挂着旧状态")
        self.step(execution, "provide_1", "running", event="redo-start")
        card.refresh_from_db()
        self.assertEqual(card.state_id, self.running.id)
        self.step(execution, "provide_1", "success", event="redo-finish")
        self.assertEqual(self.child(execution).issue_id, card.id, "重开的是原来那张卡")

    def test_waiting_then_finish_then_managed_release(self):
        execution = self.start()
        self.handoff(execution)
        link = self.child(execution)
        self.assertEqual(link.issue.state_id, self.waiting.id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.running.id, "分支等待只更新子卡，主卡保持整体执行中")
        execution.refresh_from_db()
        self.assertEqual(execution.business_status, "running")
        # While a step of the card is open the card is workflow-managed.
        response = self.client.patch(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/",
            {"state": str(self.done.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_state_locked")
        self.step(execution, "provide_1", "success", event="finish")
        self.assertTrue(self.child(execution).is_managed, "the branch still has a step to run")
        self.step(execution, "confirm_3", "success", event="finish")
        link = self.child(execution)
        self.assertEqual(link.issue.state_id, self.done.id, "the card is done only once every step is")
        self.assertFalse(link.is_managed)
        # The rest of the run is still going: the finished card is an ordinary card again, in the
        # detail view as well as in lists.
        detail = self.client.get(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/").json()
        self.assertFalse(detail["execution_active"], "a finished child card is not shown as running")
        self.assertFalse(detail["execution_waiting"])
        released = State.objects.create(
            project=self.project, workspace=self.workspace, name="Released", color="#636B9E",
            group="unstarted", sequence=26000)
        response = self.client.patch(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/",
            {"state": str(released.id)}, content_type="application/json")
        self.assertIn(response.status_code, (200, 204), response.content)
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.state_id, released.id, "a closed card is an ordinary, editable card")

    def test_main_step_after_join_still_moves_root_to_waiting(self):
        execution = self.start()
        execution.refresh_from_db()
        self.step(execution, "provide_1", "success")
        self.step(execution, "confirm_3", "success")
        self.step(execution, "other_2", "success")
        self.step(execution, "summary_4", "waiting_human")
        execution.refresh_from_db()
        self.issue.refresh_from_db()
        waiting = State.objects.get(project=self.project, external_id="waiting_human")
        self.assertEqual(execution.business_status, "waiting_human")
        self.assertEqual(self.issue.state_id, waiting.id, "汇合后的主卡步骤仍正常表达等待确认")

    def test_agent_ask_in_child_never_moves_root_to_waiting(self):
        from plane.orchestration.execution import on_agent_ask
        from plane.orchestration.models import IssueStatusChange
        execution = self.start()
        execution.refresh_from_db()
        self.step(execution, "other_2", "running")
        before = IssueStatusChange.objects.filter(issue=self.issue).count()
        result = on_agent_ask(
            execution_id=execution.id, event_id="child-agent-ask", node_ref="other_2",
            question="需要补充分支资料")
        result.refresh_from_db()
        self.issue.refresh_from_db()
        self.assertEqual(result.business_status, "running")
        self.assertEqual(self.issue.state_id, self.running.id)
        waiting = State.objects.get(project=self.project, external_id="waiting_human")
        self.assertEqual(self.child(execution, start="other_2").issue.state_id, waiting.id)
        self.assertEqual(IssueStatusChange.objects.filter(issue=self.issue).count(), before,
                         "子卡求助不得产生主卡 waiting→running 的跳变审计")
        self.assertEqual(result.approvals.get(node_ref="other_2").result, "pending")

    def test_a_failed_step_puts_its_card_in_the_failed_status(self):
        """步骤失败时子卡要显示失败，不能留在之前的栏目冒充还在进行。"""
        execution = self.start()
        self.step(execution, "provide_1", "success")
        self.step(execution, "confirm_3", "failed")
        failed = State.objects.get(project=self.project, external_id="failed")
        self.assertEqual(self.child(execution).issue.state_id, failed.id)

    def test_redispatch_unselected_historical_child_is_cancelled_not_done(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.models import NodeRuntimeRecord
        from plane.orchestration.reruns import create_rerun
        from plane.orchestration.routing_fallback import record_branch_choice
        self.version.definition = {
            "nodes": [
                {"key": "work_0", "type": "ai", "order": 0, "name": "work",
                 "dispatch": {"mode": "multiple", "byHuman": True}},
                {"key": "a_1", "type": "human_approval", "order": 1, "name": "A", "childIssue": True},
                {"key": "a_2", "type": "human_approval", "order": 2, "name": "A later"},
                {"key": "b_2", "type": "human_approval", "order": 3, "name": "B", "childIssue": True},
            ],
            "edges": [{"source": "work_0", "target": "a_1", "label": "A"},
                      {"source": "a_1", "target": "a_2"},
                      {"source": "work_0", "target": "b_2", "label": "B"}],
        }
        self.version.save(update_fields=["definition"])
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        execution = on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(execution=execution, node_key="work_0", status="success", result={
            "output": "保留业务产出", "businessCompletedAt": "2026-12-26T00:00:00Z"})
        self.step(execution, "a_1", "running")
        original = self.child(execution, "a_1")
        record_branch_choice(execution=execution, node_key="work_0", selected=["A"])
        self.step(execution, "a_1", "success")
        original.issue.refresh_from_db()
        self.assertEqual(original.issue.state_id, self.running.id,
                         "多步骤历史分支在后续步骤未开始时保持执行中")
        target = self.version.definition["nodes"][0]
        create_rerun(execution=execution, source_node_key="a_1", target_def=target,
                     feedback="换分支", event_id="redo", kind="redispatch", preserve_target_content=True)
        record_branch_choice(execution=execution, node_key="work_0", selected=["B"])
        self.step(execution, "b_2", "running")
        historical = self.child(execution, "a_1")
        historical.issue.refresh_from_db()
        self.assertEqual(historical.issue_id, original.issue_id, "换分支仍复用历史子卡")
        self.assertEqual(historical.issue.state_id, self.cancelled.id,
                         "本轮未选中的历史分支不得再显示为本轮完成")
        self.assertEqual(historical.issue.execution_link.node_key, "a_1")
        self.assertEqual(self.child(execution, "b_2").node_key, "b_2")
        unselected = NodeRuntimeRecord.objects.get(execution=execution, node_key="a_1")
        self.assertTrue(unselected.result["dispatchSkipped"])
        self.assertFalse(NodeRuntimeRecord.objects.filter(execution=execution, node_key="a_2").exists(),
                         "后续步骤从未建记录时，历史子卡仍必须保持本轮取消")

    def test_cancelling_the_run_cancels_open_child_cards(self):
        from plane.orchestration.execution import cancel_execution
        from plane.orchestration.models import WorkItemExecution
        execution = self.start()
        self.handoff(execution)
        cancel_execution(execution=WorkItemExecution.objects.get(id=execution.id), event_id="cancel")
        link = self.child(execution)
        self.assertEqual(link.issue.state_id, self.cancelled.id)
        self.assertFalse(link.is_managed)
        self.assertEqual(self.child(execution).issue_id, link.issue_id, "cancelling never deletes history")

    def test_a_new_run_reopens_the_same_child_card(self):
        from plane.orchestration.execution import cancel_execution
        from plane.orchestration.models import ExecutionIssueLink, WorkItemExecution
        first = self.start()
        cancel_execution(execution=WorkItemExecution.objects.get(id=first.id), event_id="cancel")
        original = self.child(first).issue_id
        second = self.start()
        self.assertEqual(self.child(second).issue_id, original)
        self.assertEqual(ExecutionIssueLink.objects.count(), 1)
        self.assertEqual(self.child(second).issue.state_id, self.running.id)
        from plane.orchestration.tests.conftest import DEFERRED
        self.assertEqual(len([key for key in DEFERRED if key.startswith("child_title:")]), 1,
                         "重开原子卡不得再次生成标题")

    def test_a_card_skipped_before_it_starts_is_never_created(self):
        """「提前进入下一步」把整条分支跳过去：没有开始过的子工作项不创建。"""
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        for key in ("provide_1", "confirm_3"):
            NodeRuntimeRecord.objects.create(execution=execution, node_key=key, status="skipped")
        refresh_execution_status(execution, event_id="skipped")
        self.assertEqual(self.children().count(), 0)

    def test_main_card_progress_counts_cards_not_steps(self):
        execution = self.start()
        self.step(execution, "other_2", "running")
        self.handoff(execution)
        self.step(execution, "provide_1", "waiting_human")
        from plane.orchestration.issue_activity import child_progress_json
        self.issue.refresh_from_db()
        self.assertEqual(child_progress_json(self.issue), {"child_total": 2, "child_done": 0, "child_waiting": 1, "child_failed": 0})
        self.step(execution, "confirm_3", "success")
        self.step(execution, "other_2", "success")
        self.step(execution, "provide_1", "success")
        self.assertEqual(
            {key: child_progress_json(self.issue)[key] for key in ("child_total", "child_done")},
            {"child_total": 2, "child_done": 2})

    def test_main_card_stays_running_while_only_child_steps_wait(self):
        """只有子卡步骤活动时，主卡始终表达整体执行中；等待确认留在各子卡上。"""
        from plane.orchestration.issue_state_sync import resolve_issue_state
        from plane.orchestration.models import WorkItemExecution
        self.start()
        execution = WorkItemExecution.objects.get(issue_id=self.issue.id)
        self.assertEqual(resolve_issue_state(issue=self.issue, execution=execution).id, self.running.id)
        self.handoff(execution)
        execution = WorkItemExecution.objects.get(id=execution.id)
        self.assertEqual(execution.business_status, "running")
        self.assertEqual(resolve_issue_state(issue=self.issue, execution=execution).id, self.running.id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.running.id)
        # A later step of the card is a child step too: it never competes for the root card.
        self.step(execution, "provide_1", "success")
        self.handoff(execution, node_ref="confirm_3")
        execution = WorkItemExecution.objects.get(id=execution.id)
        self.assertEqual(execution.business_status, "running")
        self.assertEqual(resolve_issue_state(issue=self.issue, execution=execution).id, self.running.id)

    def test_child_cards_are_marked_active_in_lists_and_offer_no_start(self):
        execution = self.start()
        self.handoff_confirm(execution)
        link = self.child(execution)
        url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
               f"/work-items/{link.issue_id}/status-actions/")
        body = self.client.get(url).json()
        self.assertEqual([item["kind"] for item in body["actions"]], ["approval"])
        self.assertEqual(str(execution.id), body["executionId"])
        detail = self.client.get(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/").json()
        self.assertTrue(detail["execution_active"])
        self.assertTrue(detail["execution_waiting"])
        self.assertEqual(detail["execution_managed"]["managed"], True)
        self.assertEqual(detail["execution_managed"]["stepName"], "confirm", "the card says which step it is on")
        # The board list carries the same markers, so cards show them on first load.
        listing = self.client.get(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/",
            {"group_by": "state_id", "order_by": "-created_at", "sub_issue": "true",
             "per_page": 50, "cursor": "30:0:0"}).json()
        def cards(node):
            if isinstance(node, list):
                for item in node:
                    yield from cards(item)
            elif isinstance(node, dict):
                if "id" in node and "name" in node:
                    yield node
                else:
                    for item in node.values():
                        yield from cards(item)

        row = next(item for item in cards(listing) if item["id"] == str(link.issue_id))
        self.assertTrue(row["execution_managed_active"])
        self.assertTrue(row["execution_waiting_for_user"])

    def test_periodic_reconcile_never_starts_a_run_on_a_child_card(self):
        """补启动对账给「没有执行记录的工作项」启动主流程；子卡正是这样的卡片，必须豁免。"""
        from plane.orchestration import worker
        self.start()
        with mock.patch.object(worker, "airflow_client_from_env", side_effect=RuntimeError("no engine in tests")):
            with self.assertRaises(RuntimeError):
                worker.reconcile_runs_once()
        from plane.orchestration.models import WorkItemExecution
        self.assertEqual(WorkItemExecution.objects.count(), 1, "only the root card has a run")

    def test_bulk_state_migration_never_moves_a_managed_child(self):
        from plane.services.state import migrate_state_issues
        execution = self.start()
        self.handoff(execution)
        link = self.child(execution)
        with self.assertRaises(Exception):
            migrate_state_issues(
                source=self.waiting, target=self.custom, issue_ids=[str(link.issue_id)], user_id=self.user.id)
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.state_id, self.waiting.id)
