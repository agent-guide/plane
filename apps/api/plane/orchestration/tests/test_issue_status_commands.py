# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""状态命令（issue-workflow-status-design §10 / §11）：动作配置、动作选择、预期版本、状态修复。"""
from unittest import mock

from django.test import TestCase

from plane.db.models import Issue, ProjectMember, State, WorkspaceMember
from .test_issue_state_policy import BoundWorkflowStateFixture



def two_step_graph(*, custom=None, waiting=None):
    """An entry review step that sets the work item Status, then a plain agent step."""
    data = {"name": "dept review", "message": "please review"}
    if custom:
        data["issueStateId"] = str(custom.id)
    if waiting:
        data["waitingIssueStateId"] = str(waiting.id)
    return {"version": 1, "nodes": [
        {"id": "review", "type": "human_confirm", "position": {"x": 100, "y": 100}, "data": data},
        {"id": "work", "type": "agent", "position": {"x": 240, "y": 200},
         "data": {"name": "work", "prompt": "do the work", "expertId": "agent:t1:analyst"}},
    ], "edges": [{"id": "e1", "source": "review", "target": "work"}]}

class StatusCommandTests(BoundWorkflowStateFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.binding.team.created_by
        self.member = type(self.user).objects.create_user(email="member-cmd@test.io", username="member-cmd")
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.member, role=15)
        ProjectMember.objects.create(workspace=self.workspace, project=self.project, member=self.member, role=15)
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.user, role=20)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=self.user, role=20, is_active=True)
        from django.test import Client
        self.client = Client()
        self.client.force_login(self.user)
        self.parked = State.objects.create(
            project=self.project, workspace=self.workspace, name="On hold", color="#636B9E",
            group="unstarted", sequence=26000)
        Issue.objects.filter(id=self.issue.id).update(state=self.parked)
        self.issue.refresh_from_db()
        self.url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
                    f"/work-items/{self.issue.id}/status-actions/")
        self.repair_url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
                           f"/work-items/{self.issue.id}/status-repair/")
        self.admin = type(self.member).objects.create_user(email="admin-cmd@test.io", username="admin-cmd")
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.admin, role=20)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=self.admin, role=20, is_active=True)

    def client_for(self, user):
        from django.test import Client
        client = Client()
        client.force_login(user)
        return client

    def republish(self, draft):
        """Publish a new version of the fixture workflow and rebind the project to it."""
        from plane.orchestration import workflows
        from plane.orchestration.models import WorkflowDefinition
        workflow = WorkflowDefinition.objects.create(project=self.project, name="cmd", created_by=self.user)
        workflows.update_draft(workflow=workflow, user_id=self.user.id, draft=draft)
        workflows.save_draft_version(workflow=workflow, user_id=self.user.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=self.user.id), engine_deploy_ref={})
        self.binding.workflow_version = version
        self.binding.save(update_fields=["workflow_version", "updated_at"])
        return version

    # #73 可配置的流程动作
    def test_action_name_and_roles_are_frozen_in_the_definition(self):
        draft = two_step_graph(custom=self.custom)
        draft["nodes"][0]["data"].update({"actionName": "提交主管审核", "actionRoles": ["admin"]})
        version = self.republish(draft)
        node = next(n for n in version.definition["nodes"] if n["key"] == "review_0")
        self.assertEqual(node["action"], {"name": "提交主管审核", "roles": ["admin"]})

    def test_action_name_is_shown_and_admin_only_actions_are_hidden_from_members(self):
        draft = two_step_graph(custom=self.custom)
        draft["nodes"][0]["data"].update({"actionName": "提交主管审核", "actionRoles": ["admin"]})
        self.republish(draft)
        admin_actions = self.client_for(self.admin).get(self.url).json()["actions"]
        self.assertEqual(admin_actions[0]["label"], "提交主管审核")
        self.assertTrue(admin_actions[0]["requiresAdmin"])
        self.assertEqual(self.client_for(self.member).get(self.url).json()["actions"], [])

    def test_a_member_cannot_run_an_admin_only_action_even_if_they_know_its_id(self):
        from plane.orchestration.issue_status_actions import execute_issue_action
        from plane.orchestration.services import TeamDomainError
        draft = two_step_graph(custom=self.custom)
        draft["nodes"][0]["data"]["actionRoles"] = ["admin"]
        self.republish(draft)
        with self.assertRaises(TeamDomainError) as raised:
            execute_issue_action(issue=self.issue, user=self.member, action_id="start:review_0", request_key="k1")
        self.assertEqual(raised.exception.code, "workflow_action_forbidden")

    def test_unknown_action_role_is_rejected_at_compile_time(self):
        from plane.orchestration.graph_compiler import compile_graph
        from plane.orchestration.services import TeamDomainError
        draft = two_step_graph(custom=self.custom)
        draft["nodes"][0]["data"]["actionRoles"] = ["everyone"]
        with self.assertRaises(TeamDomainError):
            compile_graph(draft)

    def test_a_later_step_can_be_a_manual_entry_only_when_configured(self):
        """§10：中间步骤缺上游输入时不得作为入口；管理员标记后才能从这里启动，上游记为已跳过。"""
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        # Not configured: only the first step is startable.
        self.assertEqual([item["id"] for item in self.client.get(self.url).json()["actions"]], ["start:analyze_0"])
        draft = two_step_graph(custom=self.custom)
        draft["nodes"][1]["data"].update({"actionName": "直接开始后续处理", "issueStateId": str(self.waiting.id)})
        self.republish(draft)
        actions = self.client.get(self.url).json()["actions"]
        self.assertEqual(sorted(item["id"] for item in actions), ["start:review_0", "start:work_1"])
        self.assertEqual(next(item for item in actions if item["id"] == "start:work_1")["label"], "直接开始后续处理")
        response = self.client.post(
            self.url, {"actionId": "start:work_1", "requestKey": "later-1"}, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        records = {r.node_key: r.status for r in NodeRuntimeRecord.objects.all()}
        self.assertEqual(records.get("review_0"), NodeRuntimeRecord.Status.SUCCESS, "upstream is recorded as skipped")

    # #74 目标不唯一时不能只传状态
    def test_a_status_shared_by_two_entry_steps_requires_choosing(self):
        # Two mutually exclusive routes both land on the same Status, and both may be started by hand.
        draft = two_step_graph(custom=self.custom)
        first, work = draft["nodes"]
        second = {"id": "review_b", "type": "human_confirm", "position": {"x": 100, "y": 300},
                  "data": {"name": "dept review b", "message": "b", "issueStateId": str(self.custom.id),
                           "actionName": "B 线"}}
        first["data"]["actionName"] = "A 线"
        draft["nodes"].append(second)
        dispatch = {"mode": "single", "prompt": "choose the route", "approverUserIds": [str(self.user.id)]}
        draft["edges"] = [
            {"id": "e1", "source": "work", "target": "review", "label": "A", "dispatch": dispatch},
            {"id": "e2", "source": "work", "target": "review_b", "label": "B", "dispatch": dispatch},
        ]
        with mock.patch("plane.orchestration.agent_directory.internal_router_id", return_value="agent:t1:router"):
            version = self.republish(draft)
        keys = {node["name"]: node["key"] for node in version.definition["nodes"]}
        response = self.client.patch(
            f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}/issues/{self.issue.id}/",
            {"state": str(self.custom.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "transition_target_required")
        # 两步都可启动，由用户在确认框里选。
        actions = self.client.get(self.url).json()["actions"]
        self.assertEqual(
            [item["id"] for item in actions],
            ["start:work_0", f"start:{keys['dept review']}", f"start:{keys['dept review b']}"])

    # #75 预期版本
    def test_a_stale_confirmation_starts_nothing(self):
        from plane.orchestration.models import WorkItemExecution
        response = self.client.post(
            self.url + "", {"actionId": "start:review_0", "requestKey": "stale-1", "expectedVersion": str(self.custom.id)},
            content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "work_item_status_conflict")
        self.assertFalse(WorkItemExecution.objects.filter(issue=self.issue).exists())

    def test_a_fresh_confirmation_starts_once(self):
        from plane.orchestration.models import WorkItemExecution
        body = {"actionId": "start:analyze_0", "requestKey": "fresh-1", "expectedVersion": str(self.parked.id)}
        first = self.client.post(self.url, body, content_type="application/json")
        self.assertEqual(first.status_code, 201, first.content)
        replay = self.client.post(self.url, body, content_type="application/json")
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(WorkItemExecution.objects.filter(issue=self.issue).count(), 1)

    # #26 从流程移除状态：现有卡片显式移到替代状态后，状态才能归档
    def test_removing_a_status_from_the_flow_lets_it_be_retired_after_its_cards_move(self):
        from plane.services.state import StateConfigurationError, archive_state, migrate_state_issues
        # The fixture flow still uses the custom status for its review step: not archivable yet.
        Issue.objects.filter(id=self.issue.id).update(state=self.custom)
        with self.assertRaises(StateConfigurationError) as raised:
            archive_state(state=self.custom)
        self.assertEqual(raised.exception.code, "state_workflow_referenced")
        # Remove it from the flow and publish; the old version keeps its own definition.
        draft = two_step_graph()
        draft["nodes"][0]["data"].pop("issueStateId", None)
        draft["nodes"][0]["data"].pop("waitingIssueStateId", None)
        self.republish(draft)
        # Cards still sitting there are moved explicitly, in a batch that can be undone.
        migrate_state_issues(source=self.custom, target=self.parked, issue_ids=[str(self.issue.id)], user_id=self.user.id)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id)
        archive_state(state=self.custom)
        self.custom.refresh_from_db()
        self.assertIsNotNone(self.custom.archived_at)

    def test_an_old_version_that_uses_a_retired_status_cannot_be_bound_again(self):
        from plane.orchestration import services
        from plane.orchestration.services import TeamDomainError
        from plane.services.state import StateConfigurationError, archive_state, migrate_state_issues
        original_version_id = self.binding.workflow_version_id
        draft = two_step_graph()
        self.republish(draft)
        Issue.objects.filter(id=self.issue.id).update(state=self.custom)
        migrate_state_issues(source=self.custom, target=self.parked, issue_ids=[str(self.issue.id)], user_id=self.user.id)
        archive_state(state=self.custom)
        old = type(self.binding.workflow_version).objects.get(id=original_version_id)
        with self.assertRaises(TeamDomainError) as raised:
            services.upgrade_binding(binding=self.binding, user_id=self.user.id, is_admin=True, workflow_version=old)
        self.assertEqual(raised.exception.code, "state_archived")
        del StateConfigurationError

    # #72 有活动执行：只能进入下游已开放的手工入口，原流程停止
    def _three_step_flow(self):
        draft = two_step_graph()
        draft["nodes"].append({"id": "finish", "type": "human_confirm", "position": {"x": 300, "y": 300},
                               "data": {"name": "结案", "message": "请结案", "approverUserIds": [str(self.user.id)],
                                        "actionName": "直接结案", "issueStateId": str(self.completed.id)}})
        draft["edges"].append({"id": "e3", "source": "work", "target": "finish"})
        return self.republish(draft)

    def _waiting_at_review(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        from plane.orchestration.execution_status import refresh_execution_status
        self._three_step_flow()
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="review_0", status=NodeRuntimeRecord.Status.WAITING_HUMAN)
        from plane.orchestration.models import BusinessApproval
        BusinessApproval.objects.create(execution=execution, node_ref="review_0")
        return refresh_execution_status(execution, event_id="wait")

    def kinds(self):
        return sorted(item["kind"] for item in self.client.get(self.url).json()["actions"])

    def test_a_card_waiting_on_a_person_cannot_be_moved_past_it(self):
        self._waiting_at_review()
        self.assertEqual(self.kinds(), ["approval"], "the open approval is in the way; answer it instead")

    def test_moving_a_running_card_on_skips_the_steps_in_between_in_the_same_run(self):
        """不另起执行：把目标步骤之前没完成的记为已跳过并写明原因，同一次执行继续。"""
        from plane.orchestration.models import WorkItemExecution
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._waiting_at_review()
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="review_0").update(
            status=NodeRuntimeRecord.Status.SUCCESS)
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="work_1", status=NodeRuntimeRecord.Status.RUNNING)
        from plane.orchestration.execution_status import refresh_execution_status
        refresh_execution_status(execution, event_id="run")
        offered = [item for item in self.client.get(self.url).json()["actions"] if item["kind"] == "handoff"]
        self.assertEqual([item["targetNodeKey"] for item in offered], ["finish_2"])
        self.assertEqual(offered[0]["label"], "直接结案")
        self.issue.refresh_from_db()
        body = {"actionId": "handoff:finish_2", "requestKey": "fwd-1", "expectedVersion": str(self.issue.state_id)}
        # 没有原因不跳过。
        self.assertEqual(self.client.post(self.url, body, content_type="application/json").status_code, 400)
        response = self.client.post(
            self.url, {**body, "reason": "货代超时，先汇总"}, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["executionId"], str(execution.id), "the same run continues")
        self.assertEqual(WorkItemExecution.objects.count(), 1, "no second run is started")
        records = {r.node_key: r for r in NodeRuntimeRecord.objects.all()}
        self.assertEqual(records["review_0"].status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(records["work_1"].status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(records["work_1"].result["skipReason"], "货代超时，先汇总")
        self.assertEqual(records["work_1"].result["skippedTo"], "finish_2")
        self.assertNotIn("finish_2", records, "the target step is left for the flow to start")

    def test_a_step_waiting_for_a_person_cannot_be_skipped(self):
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._waiting_at_review()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="work_1", status=NodeRuntimeRecord.Status.SUCCESS,
            result={"output": "x"})
        from plane.orchestration.node_skip import skip_ahead
        from plane.orchestration.services import TeamDomainError
        with self.assertRaises(TeamDomainError) as raised:
            skip_ahead(execution=execution, target_key="finish_2", reason="r", user_id=self.user.id)
        self.assertEqual(raised.exception.code, "handoff_blocked_by_step")

    def test_a_late_result_never_overwrites_a_skipped_step(self):
        from plane.orchestration.node_lifecycle import finish_node
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._waiting_at_review()
        record = execution.node_records.get(node_key="review_0")
        record.status = NodeRuntimeRecord.Status.SUCCESS
        record.result = {"skipped": True, "skipReason": "r"}
        record.save()
        outcome = finish_node(execution=execution, node_key="review_0", attempt=1, result={"output": "late"})
        self.assertEqual(outcome["reason"], "step_skipped")
        record.refresh_from_db()
        self.assertTrue(record.result["skipped"])
        self.assertEqual(record.result["lateOutput"], "late")

    # #82 状态修复
    def test_repair_recomputes_the_card_from_the_run(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        from plane.orchestration.execution_status import refresh_execution_status
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="review_0", status=NodeRuntimeRecord.Status.RUNNING)
        execution = refresh_execution_status(execution, event_id="node-start")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.custom.id)
        # Someone moved the card by hand behind the workflow's back.
        Issue.objects.filter(id=self.issue.id).update(state=self.parked)
        response = self.client_for(self.admin).post(
            self.repair_url, {"expectedStateId": str(self.parked.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["changed"], True)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.custom.id)

    def test_repair_refuses_when_the_card_is_not_in_the_state_the_admin_saw(self):
        from plane.orchestration.execution import start_execution
        start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        response = self.client_for(self.admin).post(
            self.repair_url, {"expectedStateId": str(self.custom.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "work_item_status_conflict")

    def test_repair_never_touches_a_card_without_a_running_execution(self):
        response = self.client_for(self.admin).post(self.repair_url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "execution_not_active")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id)

    def test_repair_is_for_project_admins_only(self):
        response = self.client_for(self.member).post(self.repair_url, {}, content_type="application/json")
        self.assertEqual(response.status_code, 403)

    def test_reconcile_heals_a_card_that_drifted_from_its_run(self):
        from plane.orchestration import worker
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        from plane.orchestration.execution_status import refresh_execution_status
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="review_0", status=NodeRuntimeRecord.Status.RUNNING)
        execution = refresh_execution_status(execution, event_id="node-start")
        Issue.objects.filter(id=self.issue.id).update(state=self.parked)
        with mock.patch.object(worker, "airflow_client_from_env", side_effect=RuntimeError("no engine in tests")):
            with self.assertRaises(RuntimeError):
                worker.reconcile_runs_once()
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.custom.id)


class SkippedStepWorkerTests(BoundWorkflowStateFixture, TestCase):
    """回归发现：被跳过的步骤上，数字员工那一轮停下时不能被当成“执行失败”去重试。"""

    def republish(self, draft):
        """Publish a new version of the fixture workflow and rebind the project to it."""
        from plane.orchestration import workflows
        from plane.orchestration.models import WorkflowDefinition
        workflow = WorkflowDefinition.objects.create(project=self.project, name="cmd", created_by=self.user)
        workflows.update_draft(workflow=workflow, user_id=self.user.id, draft=draft)
        workflows.save_draft_version(workflow=workflow, user_id=self.user.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=self.user.id), engine_deploy_ref={})
        self.binding.workflow_version = version
        self.binding.save(update_fields=["workflow_version", "updated_at"])
        return version

    def _skipped(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.RUNNING)
        from plane.orchestration.node_skip import skip_ahead
        return execution

    def test_a_turn_that_stops_because_its_step_was_skipped_is_not_a_failure(self):
        from unittest import mock
        from plane.orchestration import worker
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._skipped()
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.SUCCESS,
            result={"skipped": True, "skipReason": "too slow", "skippedTo": "x"})
        with mock.patch.object(worker, "_agent_invoke_inner", side_effect=AgentTurnError("node_skipped", "step was skipped")):
            worker.handle_agent_invoke(execution_id=execution.id, node_key="analyze_0", attempt=1)
        record = NodeRuntimeRecord.objects.get(execution=execution, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.SUCCESS, "not retried, not failed")
        self.assertEqual(record.result["skipReason"], "too slow", "the skip record stays")

    def test_any_error_on_an_already_skipped_step_leaves_the_record_alone(self):
        from unittest import mock
        from plane.orchestration import worker
        from plane.orchestration.agent_turn import AgentTurnError
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._skipped()
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.SUCCESS, result={"skipped": True, "skipReason": "r"})
        with mock.patch.object(worker, "_agent_invoke_inner", side_effect=AgentTurnError("gateway_unreachable", "x")):
            # Swallowed on purpose: a skipped step is over, whatever its old turn ends with.
            worker.handle_agent_invoke(execution_id=execution.id, node_key="analyze_0", attempt=1)
        record = NodeRuntimeRecord.objects.get(execution=execution, node_key="analyze_0")
        self.assertEqual(record.status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertTrue(record.result["skipped"])

    def test_no_new_turn_starts_for_a_step_that_was_already_skipped(self):
        from unittest import mock
        from plane.orchestration import worker
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        execution = self._skipped()
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.SUCCESS, result={"skipped": True})
        with mock.patch("plane.orchestration.worker.invoke_agent_node") as invoke:
            worker._agent_invoke_inner(execution_id=execution.id, node_key="analyze_0", attempt=2, human_answer=None)
        invoke.assert_not_called()

    def test_sub_item_progress_stays_on_the_main_card_after_the_run_ends(self):
        from plane.orchestration.issue_activity import child_progress_json
        from plane.orchestration.node_lifecycle import finish_node
        from plane.orchestration.node_runtime import NodeRuntimeRecord
        from plane.orchestration.child_issues import sync_child_issues
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.execution import on_engine_terminal
        from .test_child_issues import branch_graph
        self.user = self.binding.team.created_by
        definition = self.republish(branch_graph(custom=self.custom, waiting=self.waiting)).definition
        key = {node["name"]: node["key"] for node in definition["nodes"]}
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(execution=execution, node_key=key["provide"], status=NodeRuntimeRecord.Status.RUNNING)
        refresh_execution_status(execution, event_id="start")
        sync_child_issues(execution, event_id="start")
        during = child_progress_json(self.issue)
        for name in ("provide", "confirm", "other"):
            NodeRuntimeRecord.objects.get_or_create(execution=execution, node_key=key[name])
            NodeRuntimeRecord.objects.filter(execution=execution, node_key=key[name]).update(
                status=NodeRuntimeRecord.Status.RUNNING)
            refresh_execution_status(execution, event_id=f"start-{name}")
            finish_node(execution=execution, node_key=key[name], attempt=1, result={})
        on_engine_terminal(execution_id=execution.id, event_id="done", engine_status="success")
        after = child_progress_json(self.issue)
        self.assertEqual((during["child_total"], during["child_done"]), (1, 0))
        self.assertEqual((after["child_total"], after["child_done"]), (2, 2), "the main card keeps showing its child cards")
        self.issue.refresh_from_db()
        annotated = type(self.issue).objects.filter(id=self.issue.id).annotate(
            **{k: v for k, v in __import__("plane.orchestration.issue_activity", fromlist=["x"]).child_progress_annotations().items()}).first()
        self.assertEqual((annotated.child_total, annotated.child_done), (2, 2))


class MissingRoleRepairTests(BoundWorkflowStateFixture, TestCase):
    """#81：缺默认角色时的可见修复——把缺失的职责显式指定给一个状态。"""

    def test_a_missing_role_can_be_assigned_to_an_ordinary_status(self):
        from plane.services.state import StateConfigurationError, assign_runtime_role
        fixed = assign_runtime_role(state=self.custom, role="running")
        self.assertEqual(fixed.external_id, "running")
        self.custom.refresh_from_db()
        self.assertEqual(self.custom.external_id, "running")
        self.assertEqual(self.custom.external_source, "experts-runtime")

    def test_a_role_is_never_held_twice_and_only_by_a_status_in_its_group(self):
        from plane.services.state import StateConfigurationError, assign_runtime_role
        assign_runtime_role(state=self.custom, role="running")
        with self.assertRaises(StateConfigurationError) as twice:
            assign_runtime_role(state=self.waiting, role="running")
        self.assertEqual(twice.exception.code, "state_role_conflict")
        # "queued" belongs to the Backlog group: a Started Status cannot take it.
        with self.assertRaises(StateConfigurationError) as wrong_group:
            assign_runtime_role(state=self.waiting, role="queued")
        self.assertEqual(wrong_group.exception.code, "state_role_group_incompatible")

    def test_after_the_repair_the_flow_can_be_started_again(self):
        from plane.orchestration.execution import start_execution
        from plane.orchestration.issue_state_sync import missing_state_roles
        from plane.orchestration.models import WorkItemExecution
        from plane.orchestration.services import TeamDomainError
        from plane.services.state import assign_runtime_role
        # The fixture project already carries the "completed" role, so it relies on roles,
        # and every other role is missing: starting is refused rather than guessed.
        State.objects.filter(id=self.completed.id).update(external_source="experts-runtime")
        self.assertIn("running", missing_state_roles(self.project.id))
        with self.assertRaises(TeamDomainError) as blocked:
            start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        self.assertEqual(blocked.exception.code, "state_role_missing")

        def state(name, group, sequence):
            return State.objects.create(
                project=self.project, workspace=self.workspace, name=name, color="#42526E",
                group=group, sequence=sequence)

        for target, role in ((state("Backlog", "backlog", 28000), "queued"), (self.custom, "running"),
                             (self.waiting, "waiting_human"), (state("Blocked", "started", 38000), "blocked"),
                             (state("Failed", "cancelled", 47000), "failed"),
                             (state("Cancelled", "cancelled", 48000), "cancelled")):
            assign_runtime_role(state=target, role=role)
        self.assertEqual(missing_state_roles(self.project.id), [])
        start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        self.assertEqual(WorkItemExecution.objects.filter(issue=self.issue).count(), 1)

    def test_settings_page_reports_how_each_status_is_used(self):
        from plane.services.state import state_usage
        Issue.objects.filter(id=self.issue.id).update(state=self.custom)
        usage = state_usage(str(self.project.id))
        self.assertEqual(usage["cards"][str(self.custom.id)], 1)
        self.assertEqual(usage["flows"].get(str(self.custom.id), 0), 1, "the bound flow uses it on one step")
        self.assertEqual(usage["steps"][str(self.custom.id)], 1, "counted per step that uses it")
