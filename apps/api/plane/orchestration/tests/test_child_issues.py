# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""执行绑定子卡（issue-workflow-status-design §8.2）：逐条验收用例。"""
from unittest import mock

from django.test import Client, SimpleTestCase, TestCase

from plane.db.models import Issue, Project, ProjectMember, State, Workspace, WorkspaceMember
from .canvas import CANVAS_SINGLE


def child_graph(*, custom=None, waiting=None, child_only=True):
    """entry review step creates its own child card, then a plain agent step."""
    data = {"name": "dept review", "message": "please review", "childIssue": True}
    if custom:
        data["issueStateId"] = str(custom.id)
    if waiting:
        data["waitingIssueStateId"] = str(waiting.id)
    worker = {"id": "work", "type": "agent", "position": {"x": 240, "y": 200},
              "data": {"name": "work", "prompt": "do the work", "expertId": "agent:t1:analyst"}}
    if not child_only:
        worker["data"].update({"issueStateId": str(custom.id) if custom else None})
    return {"version": 1, "nodes": [
        {"id": "review", "type": "human_confirm", "position": {"x": 100, "y": 100}, "data": data}, worker,
    ], "edges": [{"id": "e1", "source": "review", "target": "work"}]}


class ChildIssueCompileTests(SimpleTestCase):
    def compile(self, graph):
        from plane.orchestration.graph_compiler import compile_graph
        return compile_graph(graph)

    def test_child_marker_is_frozen_and_the_node_leaves_the_root_alone(self):
        class Ref:
            id = "state-a"

        definition = self.compile(child_graph(custom=Ref, child_only=False))
        nodes = {node["key"]: node for node in definition["nodes"]}
        self.assertTrue(nodes["review_0"]["childIssue"])
        # Two status writers, but only one of them writes the root card.
        self.assertEqual(nodes["review_0"]["issueStateId"], "state-a")
        self.assertTrue(nodes["work_1"].get("issueStateId"))

    def test_internal_steps_cannot_create_a_child_card(self):
        graph = child_graph()
        graph["nodes"][0]["type"] = "tool"
        graph["nodes"][0]["data"] = {"name": "tool", "toolName": "t", "childIssue": True}
        from plane.orchestration.services import TeamDomainError
        with self.assertRaises(TeamDomainError):
            self.compile(graph)

    def test_untouched_definitions_keep_their_shape(self):
        definition = self.compile(dict(CANVAS_SINGLE))
        self.assertNotIn("childIssue", definition["nodes"][0])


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
                               draft=child_graph(custom=self.custom, waiting=self.waiting))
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
        # The engine reports the step as started (what the node start callback does).
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="review_0", status=NodeRuntimeRecord.Status.RUNNING)
        refresh_execution_status(execution, event_id="node-start")
        return execution

    def handoff(self, execution):
        from plane.orchestration.execution import on_human_handoff
        return on_human_handoff(execution_id=execution.id, event_id="handoff", member=None, node_ref="review_0")

    def child(self, execution):
        from plane.orchestration.models import ExecutionIssueLink
        return ExecutionIssueLink.objects.select_related("issue", "execution").get(
            execution=execution, node_key="review_0")

    # 节点开始：同一事务内创建一张真实子卡，创建者是系统账号
    def test_step_start_creates_one_real_child_card(self):
        from plane.orchestration.models import ExecutionIssueLink
        execution = self.start()
        link = self.child(execution)
        child = link.issue
        self.assertEqual(child.parent_id, self.issue.id)
        self.assertEqual(child.project_id, self.project.id)
        self.assertEqual(child.name, "dept review")
        self.assertTrue(child.created_by.is_bot)
        self.assertEqual(link.initiated_by_id, self.user.id)
        self.assertEqual(ExecutionIssueLink.objects.count(), 1)
        # The child maps to its own Status; the root stays on the overall running Status.
        self.assertEqual(child.state_id, self.custom.id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.running.id)
        from plane.orchestration.models import WorkItemExecution
        self.assertFalse(WorkItemExecution.objects.filter(issue=child).exists(), "no second run is started")

    def test_waiting_then_finish_then_managed_release(self):
        from plane.orchestration.node_lifecycle import finish_node
        execution = self.start()
        self.handoff(execution)
        link = self.child(execution)
        self.assertEqual(link.issue.state_id, self.waiting.id)
        self.issue.refresh_from_db()
        self.assertNotEqual(self.issue.state_id, self.waiting.id, "a child step never moves the root card")
        # While the step is open the card is workflow-managed.
        response = self.client.patch(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/",
            {"state": str(self.done.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_state_locked")
        finish_node(execution=execution, node_key="review_0", attempt=1, result={})
        link = self.child(execution)
        self.assertEqual(link.issue.state_id, self.done.id)
        self.assertFalse(link.is_managed)
        released = State.objects.create(
            project=self.project, workspace=self.workspace, name="Released", color="#636B9E",
            group="unstarted", sequence=26000)
        response = self.client.patch(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{link.issue_id}/",
            {"state": str(released.id)}, content_type="application/json")
        self.assertIn(response.status_code, (200, 204), response.content)
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.state_id, released.id, "a closed step leaves an ordinary, editable card")

    def test_a_failed_step_puts_its_child_card_in_the_failed_status(self):
        """步骤失败时子卡要显示失败，不能留在「处理中」冒充还在进行。"""
        from plane.orchestration.node_lifecycle import fail_node
        execution = self.start()
        fail_node(execution=execution, node_key="review_0", attempt=1, result={"error": "x"}, event_id="fail")
        link = self.child(execution)
        failed = State.objects.get(project=self.project, external_id="failed")
        self.assertEqual(link.issue.state_id, failed.id)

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
        from plane.orchestration.models import WorkItemExecution
        from plane.orchestration.models import ExecutionIssueLink
        first = self.start()
        cancel_execution(execution=WorkItemExecution.objects.get(id=first.id), event_id="cancel")
        original = self.child(first).issue_id
        second = self.start()
        self.assertEqual(self.child(second).issue_id, original)
        self.assertEqual(ExecutionIssueLink.objects.count(), 1)
        self.assertEqual(self.child(second).issue.state_id, self.custom.id)

    def test_main_card_follows_the_overall_run_while_child_steps_are_active(self):
        """§8.2：只有子卡节点在跑时，主卡按整体执行状态显示——执行中 / 等待确认，而不是停在原处。"""
        from plane.orchestration.issue_state_sync import resolve_issue_state
        self.start()
        from plane.orchestration.models import WorkItemExecution
        execution = WorkItemExecution.objects.get(issue_id=self.issue.id)
        self.assertEqual(resolve_issue_state(issue=self.issue, execution=execution).id, self.running.id)
        self.handoff(execution)
        execution = WorkItemExecution.objects.get(id=execution.id)
        self.assertEqual(resolve_issue_state(issue=self.issue, execution=execution).id,
                         State.objects.get(project=self.project, external_id="waiting_human").id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, State.objects.get(project=self.project, external_id="waiting_human").id)

    def test_child_cards_are_marked_active_in_lists_and_offer_no_start(self):
        execution = self.start()
        self.handoff(execution)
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
        link = self.child(execution)
        with self.assertRaises(Exception):
            migrate_state_issues(
                source=self.custom, target=self.waiting, issue_ids=[str(link.issue_id)], user_id=self.user.id)
        link.issue.refresh_from_db()
        self.assertEqual(link.issue.state_id, self.custom.id)
