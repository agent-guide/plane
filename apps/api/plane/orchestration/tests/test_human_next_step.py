# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""人工确认节点由审批人选下一步（docs/v2/design/human-node-branch-selection-design.md）。

覆盖：编译（byHuman / 兜底选择人）、名册校验、确认单投影、通过即写分派节点、
校验失败不改状态、分派节点被单独重置后补发确认单、兜底单候选人、
自定义表态选项保存所选、通过前必须补充内容。
"""

import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase

from plane.db.models.workspace import Workspace, WorkspaceMember
from plane.db.models.project import Project, ProjectMember
from plane.db.models.issue import Issue
from plane.orchestration import services, workflows
from plane.orchestration.execution import start_execution, on_human_handoff
from plane.orchestration.graph_compiler import compile_graph
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord, WorkflowDefinition
from plane.orchestration.services import TeamDomainError

User = get_user_model()

ANALYZE = {"id": "analyze", "type": "agent",
           "data": {"name": "analyze", "prompt": "draft", "expertId": "agent:t1:analyst"}}


def _canvas(*, by_human=True, mode="single", approvers=None, step_extra=None, dispatch_approvers=None):
    """analyze → confirm（人工）→〔Enter|Fix〕→ 两个后续人工步骤。"""
    dispatch = {"mode": mode}
    if by_human:
        dispatch["byHuman"] = True
    if dispatch_approvers is not None:
        dispatch["approverUserIds"] = dispatch_approvers
    return {
        "version": 1,
        "nodes": [
            ANALYZE,
            {"id": "confirm", "type": "human_confirm",
             "data": {"name": "confirm", "message": "ok?", "approverUserIds": approvers or [], **(step_extra or {})}},
            {"id": "enter", "type": "human_confirm", "data": {"name": "enter", "message": "go"}},
            {"id": "fix", "type": "human_confirm", "data": {"name": "fix", "message": "again"}},
        ],
        "edges": [
            {"source": "analyze", "target": "confirm"},
            {"source": "confirm", "target": "enter", "label": "Enter", "dispatch": dispatch},
            {"source": "confirm", "target": "fix", "label": "Fix", "dispatch": dispatch},
        ],
    }


CONFIRM, ROUTE, ENTER, FIX = "confirm_1", "dispatch_confirm_2", "enter_3", "fix_4"


class HumanNextStepCompileTests(SimpleTestCase):
    def test_by_human_dispatch_needs_no_router_and_takes_step_approvers(self):
        definition = compile_graph(_canvas(approvers=["u1", "u1", "u2"]))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertTrue(route["byHuman"])
        self.assertNotIn("expertId", route)
        self.assertNotIn("internalRouter", route)
        self.assertEqual(route["approverUserIds"], ["u1", "u2"])
        self.assertEqual(
            next(n for n in definition["nodes"] if n["key"] == CONFIRM)["approverUserIds"], ["u1", "u2"])

    def test_unchecked_dispatch_defaults_to_step_approvers(self):
        definition = compile_graph(_canvas(by_human=False, approvers=["u2"]))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertNotIn("byHuman", route)
        self.assertEqual(route["approverUserIds"], ["u2"])
        self.assertTrue(route["internalRouter"])

    def test_unchecked_dispatch_can_override_the_step_approvers(self):
        definition = compile_graph(_canvas(by_human=False, approvers=["u2"], dispatch_approvers=["u3"]))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertEqual(route["approverUserIds"], ["u3"])

    def test_checked_dispatch_ignores_a_separate_fallback_person(self):
        definition = compile_graph(_canvas(approvers=["u2"], dispatch_approvers=["u3"]))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertEqual(route["approverUserIds"], ["u2"])

    def test_human_step_without_approvers_leaves_definition_shape_unchanged(self):
        definition = compile_graph(_canvas(by_human=False))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertNotIn("approverUserIds", route)
        self.assertNotIn("byHuman", route)

    def test_by_human_is_only_allowed_on_human_steps(self):
        graph = {
            "version": 1,
            "nodes": [ANALYZE, {"id": "a", "type": "human_confirm", "data": {"name": "a"}},
                      {"id": "b", "type": "human_confirm", "data": {"name": "b"}}],
            "edges": [
                {"source": "analyze", "target": "a", "label": "A", "dispatch": {"mode": "single", "byHuman": True}},
                {"source": "analyze", "target": "b", "label": "B", "dispatch": {"mode": "single", "byHuman": True}},
            ],
        }
        with self.assertRaises(TeamDomainError) as raised:
            compile_graph(graph)
        self.assertEqual(raised.exception.code, "workflow_graph_invalid")

    def test_non_human_dispatch_requires_a_fallback_person(self):
        graph = {
            "version": 1,
            "nodes": [ANALYZE, {"id": "a", "type": "human_confirm", "data": {"name": "a"}},
                      {"id": "b", "type": "human_confirm", "data": {"name": "b"}}],
            "edges": [
                {"source": "analyze", "target": "a", "label": "A", "dispatch": {"mode": "single"}},
                {"source": "analyze", "target": "b", "label": "B", "dispatch": {"mode": "single"}},
            ],
        }
        with self.assertRaises(TeamDomainError) as raised:
            compile_graph(graph)
        self.assertEqual(raised.exception.code, "workflow_approver_unavailable")

    def test_non_human_dispatch_without_branches_needs_no_fallback_person(self):
        definition = compile_graph({
            "version": 1,
            "nodes": [ANALYZE, {"id": "a", "type": "human_confirm", "data": {"name": "a"}}],
            "edges": [{"source": "analyze", "target": "a"}],
        })
        self.assertEqual([n["key"] for n in definition["nodes"]], ["analyze_0", "a_1"])

    def test_malformed_fallback_person_is_rejected(self):
        with self.assertRaises(TeamDomainError) as raised:
            compile_graph(_canvas(by_human=False, dispatch_approvers="u1"))
        self.assertEqual(raised.exception.code, "workflow_graph_invalid")


class HumanNextStepTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="ns-o@test.io", username="ns-o")
        cls.colleague = User.objects.create_user(email="ns-c@test.io", username="ns-c")
        cls.ws = Workspace.objects.create(name="nsws", slug="nsws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.colleague, role=15)
        cls.project = Project.objects.create(name="nsp", identifier="NSORCH", workspace=cls.ws, created_by=cls.owner)
        ProjectMember.objects.create(workspace=cls.ws, project=cls.project, member=cls.owner, role=20, is_active=True)
        cls.team = services.create_team(
            workspace_id=cls.ws.id, user_id=cls.owner.id, is_admin=True, name="next-step team")
        for user in (cls.owner, cls.colleague):
            services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True,
                                kind="human", role="dev", user_ref=user.id)
        services.add_member(team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent",
                            role="analyst", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)

    def setUp(self):
        # SQL_ASCII 测试库：中文进 JSON 会炸——所选表态前缀 patch 为 ASCII。
        patches = [
            patch("plane.orchestration.execution.CHOSEN_OPTION_PREFIX", "[CHOSEN]"),
            # 系统判断的分派走平台内置路由：测试里指向一个员工标识，
            # 满足发布期「判断员工必选」；由审批人选下一步的流程不会用到它。
            patch("plane.orchestration.agent_directory.internal_router_id", return_value="agent:t1:router"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _publish(self, canvas, project=None):
        """发布并绑定；项目只允许一条活跃绑定，需要多次时另起项目。"""
        project = project or self.project
        # 先建卡再绑定：绑定后建卡会触发自动启动，与受控启动冲突。
        issue = Issue.objects.create(project=project, name="ns work item", created_by=self.owner)
        workflow = WorkflowDefinition.objects.create(project=project, name="ns flow", created_by=self.owner)
        workflows.update_draft(workflow=workflow, user_id=self.owner.id, draft=canvas)
        workflows.save_draft_version(workflow=workflow, user_id=self.owner.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=self.owner.id), engine_deploy_ref={})
        binding = services.bind_project(
            project=project, team=self.team, user_id=self.owner.id, is_admin=True, workflow_version=version)
        return version, binding, issue

    def _new_project(self):
        count = Project.objects.count()
        project = Project.objects.create(
            name=f"nsp{count}", identifier=f"NS{count:05d}", workspace=self.ws, created_by=self.owner)
        ProjectMember.objects.create(workspace=self.ws, project=project, member=self.owner, role=20, is_active=True)
        return project

    def _execution_without_preflight(self, binding, issue):
        """直接建执行记录：系统判断的分派在启动预检里要核对平台路由可用性，单测不走。"""
        from plane.orchestration.models import WorkItemExecution
        return WorkItemExecution.objects.create(
            issue=issue, binding=binding, frozen_context={"workflowVersionId": str(binding.workflow_version_id)})

    def _waiting(self, canvas=None, **canvas_args):
        """独立项目上发布流程，并停在 confirm 等待确认。"""
        project = Project.objects.create(
            name=f"nsp{Issue.objects.count()}", identifier=f"NS{Issue.objects.count():05d}",
            workspace=self.ws, created_by=self.owner)
        ProjectMember.objects.create(workspace=self.ws, project=project, member=self.owner, role=20, is_active=True)
        workflow = WorkflowDefinition.objects.create(project=project, name="ns flow", created_by=self.owner)
        workflows.update_draft(workflow=workflow, user_id=self.owner.id, draft=canvas or _canvas(**canvas_args))
        workflows.save_draft_version(workflow=workflow, user_id=self.owner.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=self.owner.id), engine_deploy_ref={})
        # 先建卡再绑定：绑定后建卡会触发自动启动，与受控启动冲突。
        issue = Issue.objects.create(project=project, name="ns work item", created_by=self.owner)
        binding = services.bind_project(
            project=project, team=self.team, user_id=self.owner.id, is_admin=True, workflow_version=version)
        execution = start_execution(issue=issue, binding=binding, user_id=self.owner.id)
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0",
            status=NodeRuntimeRecord.Status.SUCCESS, result={"output": "draft"})
        NodeRuntimeRecord.objects.create(execution=execution, node_key=CONFIRM, status=NodeRuntimeRecord.Status.RUNNING)
        # 传感器首次探测到节点时才建记录；这里提前建齐，断言直接读记录。
        for key in (ROUTE, ENTER, FIX):
            NodeRuntimeRecord.objects.create(execution=execution, node_key=key)
        execution.business_status = "waiting_human"
        execution.save(update_fields=["business_status"])
        on_human_handoff(execution_id=execution.id, event_id="handoff:ns", member=None, node_ref=CONFIRM)
        approval = BusinessApproval.objects.get(
            execution=execution, node_ref=CONFIRM, result=BusinessApproval.Result.PENDING)
        return execution, approval, version

    def _answer(self, approval, payload):
        client = Client()
        client.force_login(self.owner)
        return client.post(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
            payload, content_type="application/json")

    def _start_node(self, execution, node_key):
        import os
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "ns-token"
        if not execution.engine_run_ref:
            execution.engine_run_ref = str(execution.id)
            execution.save(update_fields=["engine_run_ref"])
        response = Client().post(
            f"/api/internal/workflow-runs/{execution.engine_run_ref}/nodes/{node_key}/start/",
            {"eventId": f"start:{node_key}"}, content_type="application/json",
            HTTP_X_ORCHESTRATION_TOKEN="ns-token")
        self.assertEqual(response.status_code, 200, response.content)
        return response

    def _record(self, execution, node_key):
        return NodeRuntimeRecord.objects.get(execution=execution, node_key=node_key)


class HumanNextStepAnswerTests(HumanNextStepTestBase):
    def test_confirmation_lists_next_steps(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        client = Client()
        client.force_login(self.owner)
        body = client.get(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/").json()
        mine = next(a for a in body if a["id"] == approval.id)
        self.assertEqual(mine["nextSteps"], {
            "options": [{"label": "Enter", "value": "Enter"}, {"label": "Fix", "value": "Fix"}],
            "selectionMode": "single",
        })
        self.assertTrue(mine["humanNode"])
        self.assertFalse(mine["contentRequired"])

    def test_approve_without_a_next_step_changes_nothing(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {"decision": "approved", "reason": "looks fine"})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "next_step_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.WAITING_HUMAN)

    def test_approve_with_an_unknown_next_step_changes_nothing(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        for selected in (["Nowhere"], ["Enter", "Fix"]):
            response = self._answer(approval, {"decision": "approved", "selectedBranches": selected})
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(response.json()["code"], "next_step_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)

    def test_approve_writes_the_chosen_next_step_and_prunes_the_rest(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {"decision": "approved", "reason": "go on",
                                           "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        route = self._record(execution, ROUTE)
        self.assertEqual(route.status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(route.result["chosenBranches"], ["Enter"])
        self.assertEqual(route.result["selectionSource"], "human")
        confirm = self._record(execution, CONFIRM)
        self.assertEqual(confirm.status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(confirm.result["chosenBranches"], ["Enter"])
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.SKIPPED)
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.APPROVED)

    def test_multiple_selection_runs_every_chosen_step(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)], mode="multiple")
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter", "Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["chosenBranches"], ["Enter", "Fix"])
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.PENDING)

    def test_reject_needs_no_next_step(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {"decision": "rejected", "reason": "redo",
                                           "redoAction": "redo_content"})
        self.assertEqual(response.status_code, 200, response.content)
        # 重新生成内容：上游业务节点与确认节点重做，所选下一步随之作废
        self.assertEqual(self._record(execution, "analyze_0").status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.PENDING)
        self.assertNotIn("chosenBranches", self._record(execution, ROUTE).result)

    def test_redo_clears_a_previously_chosen_next_step(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        from plane.orchestration.execution import on_human_return
        on_human_return(execution_id=execution.id, node_ref=ENTER, feedback="back", event_id="return:ns",
                        target_node_ref=CONFIRM, requested_by=self.owner, approval_id=None)
        for key in (CONFIRM, ROUTE, ENTER):
            record = self._record(execution, key)
            self.assertEqual(record.status, NodeRuntimeRecord.Status.PENDING, key)
            self.assertNotIn("chosenBranches", record.result, key)

    def _finish_rerun(self, execution):
        from unittest.mock import Mock
        from plane.orchestration.reruns import handle_rerun
        operation = execution.reruns.order_by("-created_at").first()
        self.assertIsNotNone(operation)
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=Mock()):
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)

    def test_rejudging_the_next_step_asks_the_approver_again(self):
        from plane.orchestration.tests.conftest import DEFERRED
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.SKIPPED)
        # 下游人工步骤驳回并选「重新判断下一步」：分派节点及其下游重做，确认节点保持成功
        self._start_node(execution, ENTER)
        downstream = BusinessApproval.objects.get(
            execution=execution, node_ref=ENTER, result=BusinessApproval.Result.PENDING)
        response = self._answer(downstream, {"decision": "rejected", "reason": "", "redoAction": "redispatch"})
        self.assertEqual(response.status_code, 200, response.content)
        self._finish_rerun(execution)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.SUCCESS)
        route = self._record(execution, ROUTE)
        self.assertEqual(route.status, NodeRuntimeRecord.Status.PENDING)
        self.assertNotIn("chosenBranches", route.result)
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.PENDING)
        # 分派节点由审批人选：启动时不调模型，直接发选下一步的确认单
        DEFERRED.clear()
        self._start_node(execution, ROUTE)
        self.assertEqual(self._record(execution, ROUTE).status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        reopened = BusinessApproval.objects.get(
            execution=execution, node_ref=ROUTE, kind=BusinessApproval.Kind.BRANCH_SELECTION,
            result=BusinessApproval.Result.PENDING)
        self.assertEqual([c.user_id for c in reopened.candidates.all()], [self.owner.id])
        self.assertFalse(any(task == "orchestration.agent_invoke" for task, _payload, _lock in DEFERRED.values()))
        self.assertEqual(self._answer(reopened, {"decision": "rejected", "retryRouting": True}).status_code, 400)
        response = self._answer(reopened, {"decision": "approved", "selectedBranches": ["Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["chosenBranches"], ["Fix"])
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.SKIPPED)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.PENDING)

    def test_a_failed_next_step_write_leaves_the_confirmation_answerable(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        with patch("plane.orchestration.routing_fallback.apply_human_next_step",
                   side_effect=TeamDomainError("next_step_required")):
            response = self._answer(approval, {"decision": "approved", "reason": "go on",
                                               "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 400, response.content)
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertIsNone(approval.answered_by)
        confirm = self._record(execution, CONFIRM)
        self.assertEqual(confirm.status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        self.assertNotIn("output", confirm.result)
        self.assertNotIn("chosenBranches", self._record(execution, ROUTE).result)
        # 确认单仍在待答：正常作答可以继续
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["chosenBranches"], ["Fix"])

    def test_timeline_shows_what_the_person_chose(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        self._answer(approval, {"decision": "approved", "reason": "go on", "selectedBranches": ["Enter"]})
        client = Client()
        client.force_login(self.owner)
        response = client.get(
            f"/api/workspaces/{self.ws.slug}/projects/{execution.issue.project_id}"
            f"/work-items/{execution.issue_id}/runtime/")
        self.assertEqual(response.status_code, 200, response.content)
        segments = response.json()["executions"]
        event = next(e for segment in segments for e in segment["timeline"]
                     if e["kind"] == "approval" and e["status"] == "approved")
        self.assertEqual(event["chosenBranches"], ["Enter"])
        self.assertFalse(event["agentAsk"])
        self.assertEqual(event["output"], "go on")


class ChosenOptionTests(HumanNextStepTestBase):
    OPTIONS = [{"label": "Conditional", "value": "conditional"}, {"label": "Stop", "value": "reject", "terminal": True}]

    def _with_options(self):
        execution, approval, version = self._waiting(approvers=[str(self.owner.id)])
        definition = json.loads(json.dumps(version.definition))
        next(n for n in definition["nodes"] if n["key"] == CONFIRM)["options"] = self.OPTIONS
        type(version).objects.filter(id=version.id).update(definition=definition)
        approval.options = self.OPTIONS
        approval.save(update_fields=["options"])
        return execution, approval

    def test_chosen_option_leads_the_step_output(self):
        execution, approval = self._with_options()
        response = self._answer(approval, {"decision": "approved", "reason": "fix the amount",
                                           "optionValue": "conditional", "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "[CHOSEN]Conditional\nfix the amount")
        self.assertEqual(result["chosenOption"], {"value": "conditional", "label": "Conditional"})

    def test_chosen_option_without_a_note_is_still_recorded(self):
        execution, approval = self._with_options()
        response = self._answer(approval, {"decision": "approved", "optionValue": "conditional",
                                           "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, CONFIRM).result["output"], "[CHOSEN]Conditional")

    def test_default_approve_output_is_unchanged(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {"decision": "approved", "reason": "fine",
                                           "optionValue": "approve", "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "fine")
        self.assertNotIn("chosenOption", result)

    def test_terminal_option_is_recorded_before_the_run_ends(self):
        execution, approval = self._with_options()
        response = self._answer(approval, {"decision": "rejected", "reason": "", "optionValue": "reject"})
        self.assertEqual(response.status_code, 200, response.content)
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "[CHOSEN]Stop")
        self.assertEqual(result["chosenOption"]["label"], "Stop")
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.CANCELLED)


class ContentRequiredTests(HumanNextStepTestBase):
    def _with_content_required(self):
        return self._waiting(approvers=[str(self.owner.id)], step_extra={"freeText": True})

    def test_approve_needs_a_note_or_an_attachment(self):
        execution, approval, _ = self._with_content_required()
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "approval_content_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.WAITING_HUMAN)

    def test_a_note_satisfies_the_requirement(self):
        execution, approval, _ = self._with_content_required()
        response = self._answer(approval, {"decision": "approved", "reason": "gross weight 480",
                                           "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.SUCCESS)

    def test_an_attached_file_satisfies_the_requirement(self):
        execution, approval, _ = self._with_content_required()
        approval.attachment_ids = ["00000000-0000-0000-0000-000000000001"]
        approval.save(update_fields=["attachment_ids"])
        with patch("plane.orchestration.views.answer_attachment_results", return_value=([], [])):
            response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.SUCCESS)

    def test_requirement_is_exposed_on_the_confirmation(self):
        _execution, approval, _ = self._with_content_required()
        client = Client()
        client.force_login(self.owner)
        body = client.get(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/").json()
        self.assertTrue(next(a for a in body if a["id"] == approval.id)["contentRequired"])

    def test_unchecked_step_still_approves_without_content(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.SUCCESS)


class FallbackPersonTests(HumanNextStepTestBase):
    def _system_routed_execution(self, dispatch_approvers=None):
        from plane.orchestration.models import NodeRuntimeRecord as NRR
        project = self._new_project()
        _version, binding, issue = self._publish(_canvas(
            by_human=False, dispatch_approvers=dispatch_approvers), project=project)
        execution = self._execution_without_preflight(binding, issue)
        NRR.objects.create(execution=execution, node_key=ROUTE, status=NRR.Status.FAILED)
        route = next(n for n in _version.definition["nodes"] if n["key"] == ROUTE)
        return execution, route

    def test_fallback_goes_only_to_the_configured_person(self):
        from plane.orchestration.routing_fallback import open_branch_selection
        execution, route = self._system_routed_execution([str(self.colleague.id)])
        approval = open_branch_selection(execution=execution, node=route)
        self.assertEqual([c.user_id for c in approval.candidates.all()], [self.colleague.id])
        self.assertEqual(route["approverUserIds"], [str(self.colleague.id)])

    def test_fallback_without_a_person_goes_to_the_whole_team(self):
        from plane.orchestration.routing_fallback import open_branch_selection
        execution, route = self._system_routed_execution()
        self.assertNotIn("approverUserIds", route)
        approval = open_branch_selection(execution=execution, node=route)
        self.assertEqual(
            {c.user_id for c in approval.candidates.all()}, {self.owner.id, self.colleague.id})


class RosterTests(HumanNextStepTestBase):
    def test_start_rejects_a_fallback_person_outside_the_team(self):
        outsider = User.objects.create_user(email="ns-x@test.io", username="ns-x")
        _version, binding, issue = self._publish(_canvas(by_human=False, dispatch_approvers=[str(outsider.id)]))
        with self.assertRaises(TeamDomainError) as raised:
            start_execution(issue=issue, binding=binding, user_id=self.owner.id)
        self.assertEqual(raised.exception.code, "workflow_approver_not_in_team")

    def test_compiled_definition_carries_the_fallback_person(self):
        version, _binding, _issue = self._publish(_canvas(by_human=False, dispatch_approvers=[str(self.colleague.id)]))
        route = next(n for n in version.definition["nodes"] if n["key"] == ROUTE)
        self.assertEqual(route["approverUserIds"], [str(self.colleague.id)])
