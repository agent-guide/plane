# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""人工确认节点固定由处理人选下一步（docs/v2/design/human-node-branch-selection-design.md）。

覆盖：编译（所有人工分支均为 byHuman）、确认单投影、通过即写分派节点、
校验失败不改状态、分派节点被单独重置后补发确认单、自定义表态选项保存所选、
通过前必须补充内容。数字员工、工具节点仍走系统判断与人工兜底。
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


def _canvas(*, mode="single", approvers=None):
    """analyze → confirm（人工）→〔Enter|Fix〕→ 两个后续人工步骤。"""
    dispatch = {"mode": mode}
    return {
        "version": 1,
        "nodes": [
            ANALYZE,
            {"id": "confirm", "type": "human_confirm",
             "data": {"name": "confirm", "message": "ok?", "approverUserIds": approvers or []}},
            {"id": "enter", "type": "human_confirm", "data": {"name": "enter", "message": "go"}},
            {"id": "fix", "type": "human_confirm", "data": {"name": "fix", "message": "again"}},
        ],
        "edges": [
            {"source": "analyze", "target": "confirm"},
            {"source": "confirm", "target": "enter", "label": "Enter", "dispatch": dispatch},
            {"source": "confirm", "target": "fix", "label": "Fix", "dispatch": dispatch},
        ],
    }


CONFIRM, ROUTE, ENTER, FIX = "confirm_1", "confirm_1", "enter_2", "fix_3"


class HumanNextStepCompileTests(SimpleTestCase):
    def test_human_dispatch_always_needs_no_router_and_takes_step_approvers(self):
        definition = compile_graph(_canvas(approvers=["u1", "u1", "u2"]))
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertTrue(route["dispatch"]["byHuman"])
        self.assertNotIn("expertId", route["dispatch"])
        self.assertNotIn("internalRouter", route["dispatch"])
        self.assertNotIn("prompt", route["dispatch"])
        self.assertEqual(route["approverUserIds"], ["u1", "u2"])
        self.assertEqual(
            next(n for n in definition["nodes"] if n["key"] == CONFIRM)["approverUserIds"], ["u1", "u2"])

    def test_human_dispatch_without_approvers_is_still_human_decided(self):
        definition = compile_graph(_canvas())
        route = next(n for n in definition["nodes"] if n["key"] == ROUTE)
        self.assertNotIn("approverUserIds", route)
        self.assertTrue(route["dispatch"]["byHuman"])
        self.assertNotIn("internalRouter", route["dispatch"])

    def test_human_dispatch_does_not_accept_system_routing_fields(self):
        canvas = _canvas(approvers=["u2"])
        for edge in canvas["edges"]:
            if edge["source"] == "confirm":
                edge["dispatch"] = {
                    "mode": "single", "prompt": "system chooses", "expertId": "agent:t1:router",
                    "approverUserIds": ["u3"],
                }
        route = next(n for n in compile_graph(canvas)["nodes"] if n["key"] == ROUTE)
        self.assertTrue(route["dispatch"]["byHuman"])
        self.assertEqual(route["approverUserIds"], ["u2"])
        self.assertNotIn("prompt", route["dispatch"])
        self.assertNotIn("expertId", route["dispatch"])
        self.assertNotIn("internalRouter", route["dispatch"])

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

    def test_malformed_fallback_person_is_rejected_on_non_human_steps(self):
        graph = {
            "version": 1,
            "nodes": [ANALYZE, {"id": "a", "type": "human_confirm", "data": {"name": "a"}}],
            "edges": [{"source": "analyze", "target": "a", "label": "A",
                       "dispatch": {"mode": "single", "approverUserIds": "u1"}}],
        }
        with self.assertRaises(TeamDomainError) as raised:
            compile_graph(graph)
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
        for key in (ENTER, FIX):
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
    def test_assigned_team_member_without_project_role_can_cancel_from_inbox(self):
        approver = User.objects.create_user(email="inbox-cancel@test.io", username="inbox-cancel")
        WorkspaceMember.objects.create(workspace=self.ws, member=approver, role=15)
        services.add_member(
            team=self.team, user_id=self.owner.id, is_admin=True,
            kind="human", role="approver", user_ref=approver.id)
        execution, approval, _ = self._waiting(approvers=[str(approver.id)])
        client = Client()
        client.force_login(approver)
        response = client.post(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
            {"cancelExecution": True}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["businessStatus"], "cancelled")
        approval.refresh_from_db()
        execution.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.CANCELLED)
        self.assertEqual(execution.business_status, "cancelled")
        _other_execution, other_approval, _ = self._waiting(approvers=[str(self.owner.id)])
        denied = client.post(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{other_approval.id}/",
            {"cancelExecution": True}, content_type="application/json")
        self.assertEqual(denied.status_code, 404, denied.content)
        other_approval.refresh_from_db()
        self.assertEqual(other_approval.result, BusinessApproval.Result.PENDING)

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
        self.assertEqual(route.result["dispatch"]["chosenBranches"], ["Enter"])
        self.assertEqual(route.result["dispatch"]["selectionSource"], "human")
        confirm = self._record(execution, CONFIRM)
        self.assertEqual(confirm.status, NodeRuntimeRecord.Status.SUCCESS)
        self.assertEqual(confirm.result["dispatch"]["chosenBranches"], ["Enter"])
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.SKIPPED)
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.APPROVED)

    def test_multiple_selection_runs_every_chosen_step(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)], mode="multiple")
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter", "Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["dispatch"]["chosenBranches"], ["Enter", "Fix"])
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
        self.assertFalse((self._record(execution, ROUTE).result.get("dispatch") or {}).get("chosenBranches"))

    def test_redo_clears_a_previously_chosen_next_step(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        self._answer(approval, {"decision": "approved", "selectedBranches": ["Enter"]})
        from plane.orchestration.execution import on_human_return
        on_human_return(execution_id=execution.id, node_ref=ENTER, feedback="back", event_id="return:ns",
                        target_node_ref=CONFIRM, requested_by=self.owner, approval_id=None)
        for key in (CONFIRM, ROUTE, ENTER):
            record = self._record(execution, key)
            self.assertEqual(record.status, NodeRuntimeRecord.Status.PENDING, key)
            self.assertFalse((record.result.get("dispatch") or {}).get("chosenBranches"), key)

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
        self._answer(approval, {"decision": "approved", "reason": "confirmed output", "selectedBranches": ["Enter"]})
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.SKIPPED)
        # 下游人工步骤驳回并选「重新判断下一步」：分派节点及其下游重做，确认节点保持成功
        self._start_node(execution, ENTER)
        downstream = BusinessApproval.objects.get(
            execution=execution, node_ref=ENTER, result=BusinessApproval.Result.PENDING)
        response = self._answer(downstream, {"decision": "rejected", "reason": "choose again", "redoAction": "redispatch"})
        self.assertEqual(response.status_code, 200, response.content)
        # 仅分派重做：真实人工源重新等待确认，原业务产出保留。
        self._finish_rerun(execution)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.PENDING)
        self.assertTrue(self._record(execution, CONFIRM).result.get("output"))
        route = self._record(execution, ROUTE)
        self.assertEqual(route.status, NodeRuntimeRecord.Status.PENDING)
        self.assertFalse((route.result.get("dispatch") or {}).get("chosenBranches"))
        self.assertEqual(self._record(execution, ENTER).status, NodeRuntimeRecord.Status.PENDING)
        self.assertEqual(self._record(execution, FIX).status, NodeRuntimeRecord.Status.PENDING)
        # 分派节点由审批人选：启动时不调模型，直接发选下一步的确认单
        DEFERRED.clear()
        self._start_node(execution, ROUTE)
        self.assertEqual(self._record(execution, ROUTE).status, NodeRuntimeRecord.Status.WAITING_HUMAN)
        reopened = BusinessApproval.objects.get(
            execution=execution, node_ref=ROUTE, kind=BusinessApproval.Kind.HUMAN,
            result=BusinessApproval.Result.PENDING)
        self.assertEqual([c.user_id for c in reopened.candidates.all()], [self.owner.id])
        self.assertFalse(any(task == "orchestration.agent_invoke" for task, _payload, _lock in DEFERRED.values()))
        self.assertEqual(self._answer(reopened, {"decision": "rejected", "retryRouting": True}).status_code, 400)
        response = self._answer(reopened, {"decision": "approved", "selectedBranches": ["Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["dispatch"]["chosenBranches"], ["Fix"])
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
        self.assertFalse((self._record(execution, ROUTE).result.get("dispatch") or {}).get("chosenBranches"))
        # 确认单仍在待答：正常作答可以继续
        response = self._answer(approval, {"decision": "approved", "selectedBranches": ["Fix"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self._record(execution, ROUTE).result["dispatch"]["chosenBranches"], ["Fix"])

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


class BranchSupplementTests(HumanNextStepTestBase):
    def test_single_branch_supplement_is_saved_and_shown_on_the_timeline(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        response = self._answer(approval, {
            "decision": "approved", "reason": "common note", "selectedBranches": ["Enter"],
            "branchSupplements": [{"branch": "Enter", "reason": "branch-only material", "attachmentIds": []}],
        })
        self.assertEqual(response.status_code, 200, response.content)
        approval.refresh_from_db()
        self.assertEqual(approval.branch_supplements, [
            {"branch": "Enter", "reason": "branch-only material", "attachmentIds": []}])
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "common note")
        self.assertEqual(result["branchSupplements"][0]["output"], "branch-only material")
        client = Client()
        client.force_login(self.owner)
        runtime = client.get(
            f"/api/workspaces/{self.ws.slug}/projects/{execution.issue.project_id}"
            f"/work-items/{execution.issue_id}/runtime/").json()
        event = next(e for segment in runtime["executions"] for e in segment["timeline"]
                     if e["kind"] == "approval" and e["status"] == "approved")
        self.assertEqual(event["output"], "common note")
        self.assertEqual(event["branchSupplements"][0]["branch"], "Enter")
        self.assertEqual(event["branchSupplements"][0]["output"], "branch-only material")

    def test_multiple_branch_supplements_keep_their_own_content(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)], mode="multiple")
        response = self._answer(approval, {
            "decision": "approved", "selectedBranches": ["Enter", "Fix"],
            "branchSupplements": [
                {"branch": "Fix", "reason": "fix file", "attachmentIds": []},
                {"branch": "Enter", "reason": "enter file", "attachmentIds": []},
            ],
        })
        self.assertEqual(response.status_code, 200, response.content)
        approval.refresh_from_db()
        # 存储顺序跟所选方向一致，而非请求里的乱序。
        self.assertEqual([x["branch"] for x in approval.branch_supplements], ["Enter", "Fix"])
        outputs = self._record(execution, CONFIRM).result["branchSupplements"]
        self.assertEqual([x["output"] for x in outputs], ["enter file", "fix file"])

    def test_unselected_or_duplicate_branch_supplement_is_rejected_without_state_change(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        for supplements in (
            [{"branch": "Fix", "reason": "not selected", "attachmentIds": []}],
            [{"branch": "Enter", "reason": "a", "attachmentIds": []},
             {"branch": "Enter", "reason": "b", "attachmentIds": []}],
        ):
            response = self._answer(approval, {
                "decision": "approved", "selectedBranches": ["Enter"], "branchSupplements": supplements})
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(response.json()["code"], "next_step_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.WAITING_HUMAN)

    def test_invalid_branch_attachment_is_visible_and_does_not_approve(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        approval.branch_supplements = [{"branch": "Enter", "reason": "keep this draft", "attachmentIds": []}]
        approval.save(update_fields=["branch_supplements"])
        response = self._answer(approval, {
            "decision": "approved", "selectedBranches": ["Enter"],
            "branchSupplements": [{"branch": "Enter", "reason": "", "attachmentIds": [
                "00000000-0000-0000-0000-000000000001"]}],
        })
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "approval_content_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)
        self.assertEqual(approval.branch_supplements[0]["reason"], "keep this draft")
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.WAITING_HUMAN)

    def test_unuploaded_asset_cannot_support_approval_or_rejection(self):
        from plane.db.models import FileAsset
        _execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        asset = FileAsset.objects.create(
            workspace=self.ws, user=self.owner, asset=f"pending/{approval.id}.txt",
            attributes={"name": "pending.txt"}, size=7, is_uploaded=False)
        response = self._answer(approval, {
            "decision": "approved", "selectedBranches": ["Enter"],
            "branchSupplements": [{"branch": "Enter", "reason": "", "attachmentIds": [str(asset.id)]}],
        })
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "approval_content_required")
        response = self._answer(approval, {"decision": "rejected", "attachment_ids": [str(asset.id)]})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["code"], "approval_content_required")
        approval.refresh_from_db()
        self.assertEqual(approval.result, BusinessApproval.Result.PENDING)

    def test_branch_assets_are_not_public_and_deselected_assets_are_reclaimed(self):
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from plane.db.models import FileAsset
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        assets = []
        for name in ("enter.txt", "fix.txt"):
            path = default_storage.save(f"branch-supplement/{name}-{execution.id}", ContentFile(name.encode()))
            assets.append(FileAsset.objects.create(
                workspace=self.ws, user=self.owner, asset=path, attributes={"name": name},
                size=len(name), is_uploaded=True))
        client = Client()
        client.force_login(self.owner)
        for branch, asset in (("Enter", assets[0]), ("Fix", assets[1])):
            response = client.post(
                f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/attachments/",
                {"asset_id": str(asset.id), "branch": branch}, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
        approval.refresh_from_db()
        self.assertEqual(approval.attachment_ids, [])
        self.assertEqual(len(approval.branch_supplements), 2)
        listed = client.get(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/").json()
        restored = next(item for item in listed if item["id"] == approval.id)
        self.assertEqual(
            {entry["branch"]: entry["attachments"][0]["name"] for entry in restored["branchSupplements"]},
            {"Enter": "enter.txt", "Fix": "fix.txt"})
        saved = client.patch(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/attachments/",
            {"branch": "Enter", "reason": "persisted note"}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        approval.refresh_from_db()
        enter_draft = next(item for item in approval.branch_supplements if item["branch"] == "Enter")
        self.assertEqual(enter_draft["reason"], "persisted note")
        self.assertEqual(enter_draft["attachmentIds"], [str(assets[0].id)])

        response = self._answer(approval, {
            "decision": "approved", "reason": "public note", "selectedBranches": ["Enter"],
            "branchSupplements": [{"branch": "Enter", "reason": "enter only", "attachmentIds": [str(assets[0].id)]}],
        })
        self.assertEqual(response.status_code, 200, response.content)
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "public note")
        self.assertIn(str(assets[0].id), result["branchSupplements"][0]["output"])
        self.assertNotIn(str(assets[1].id), result["output"])
        self.assertTrue(FileAsset.objects.filter(id=assets[0].id).exists())
        self.assertFalse(FileAsset.objects.filter(id=assets[1].id).exists())
        runtime = client.get(
            f"/api/workspaces/{self.ws.slug}/projects/{execution.issue.project_id}"
            f"/work-items/{execution.issue_id}/runtime/").json()
        event = next(e for segment in runtime["executions"] for e in segment["timeline"]
                     if e["kind"] == "approval" and e["status"] == "approved")
        self.assertEqual(event["branchSupplements"][0]["attachments"], [
            {"id": str(assets[0].id), "name": "enter.txt"}])

    def test_next_confirmation_has_downloadable_answer_attachments_without_machine_ids(self):
        from plane.db.models import FileAsset
        from plane.orchestration.views import _approval_json
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)], mode="multiple")
        asset = FileAsset.objects.create(
            workspace=self.ws, user=self.owner, asset=f"answers/{approval.id}.pdf",
            attributes={"name": "合同.pdf"}, size=100, is_uploaded=True)
        sibling_asset = FileAsset.objects.create(
            workspace=self.ws, user=self.owner, asset=f"answers/{approval.id}-sibling.pdf",
            attributes={"name": "兄弟分支.pdf"}, size=100, is_uploaded=True)
        response = self._answer(approval, {
            "decision": "approved", "reason": "申报地海关：徐州海关", "selectedBranches": ["Enter", "Fix"],
            "attachment_ids": [str(asset.id)],
            "branchSupplements": [{"branch": "Fix", "reason": "另一分支专用",
                                   "attachmentIds": [str(sibling_asset.id)]}],
        })
        self.assertEqual(response.status_code, 200, response.content)
        # 数字员工消费的节点 output 保留 file_id，不能为了人的展示破坏读取链。
        source_output = self._record(execution, CONFIRM).result["output"]
        self.assertIn(f"file_id={asset.id}", source_output)
        self.assertIn(str(sibling_asset.id),
                      self._record(execution, CONFIRM).result["branchSupplements"][0]["output"])

        target = self._record(execution, ENTER)
        target.status = NodeRuntimeRecord.Status.RUNNING
        target.save(update_fields=["status"])
        on_human_handoff(execution_id=execution.id, event_id="handoff:enter:with-asset",
                         member=None, node_ref=ENTER)
        next_approval = BusinessApproval.objects.get(
            execution=execution, node_ref=ENTER, result=BusinessApproval.Result.PENDING)
        body = _approval_json(next_approval)
        self.assertIn("申报地海关：徐州海关", body["question"])
        self.assertNotIn(str(asset.id), body["question"])
        self.assertNotIn("合同.pdf", body["question"])
        self.assertEqual(body["contextAttachments"], [{"id": str(asset.id), "name": "合同.pdf"}])

        # 旧确认单的 question 已带引用块：接口投影同源清理，不必重写历史数据。
        next_approval.question = f"{next_approval.question}\n- 合同.pdf\n  file_id={asset.id}"
        next_approval.save(update_fields=["question"])
        legacy = _approval_json(next_approval)
        self.assertNotIn("file_id=", legacy["question"])
        self.assertNotIn(str(asset.id), legacy["question"])
        self.assertEqual(legacy["contextAttachments"], body["contextAttachments"])

    def test_shared_asset_can_be_deleted_only_after_its_last_reference_is_removed(self):
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from plane.db.models import FileAsset
        _execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        path = default_storage.save(f"branch-supplement/shared-{approval.id}.txt", ContentFile(b"shared"))
        asset = FileAsset.objects.create(
            workspace=self.ws, user=self.owner, asset=path, attributes={"name": "shared.txt"},
            size=6, is_uploaded=True)
        client = Client()
        client.force_login(self.owner)
        url = f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/attachments/"
        self.assertEqual(client.post(url, {"asset_id": str(asset.id)}, content_type="application/json").status_code, 200)
        self.assertEqual(client.post(
            url, {"asset_id": str(asset.id), "branch": "Enter"}, content_type="application/json").status_code, 200)
        first = client.delete(f"{url}?asset_id={asset.id}&branch=Enter")
        self.assertEqual(first.status_code, 200, first.content)
        self.assertFalse(first.json()["deleteAllowed"])
        self.assertTrue(FileAsset.objects.filter(id=asset.id).exists())
        second = client.delete(f"{url}?asset_id={asset.id}")
        self.assertEqual(second.status_code, 200, second.content)
        self.assertTrue(second.json()["deleteAllowed"])

    def test_reject_does_not_store_branch_supplements(self):
        execution, approval, _ = self._waiting(approvers=[str(self.owner.id)])
        # 上传期间产生的方向草稿也必须在驳回成功后作废。
        approval.branch_supplements = [{"branch": "Enter", "reason": "draft", "attachmentIds": []}]
        approval.save(update_fields=["branch_supplements"])
        response = self._answer(approval, {
            "decision": "rejected", "reason": "redo", "redoAction": "redo_content",
            "branchSupplements": [{"branch": "Enter", "reason": "not work output", "attachmentIds": []}],
        })
        self.assertEqual(response.status_code, 200, response.content)
        approval.refresh_from_db()
        self.assertEqual(approval.branch_supplements, [])
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.PENDING)

    def test_downstream_receives_only_related_branch_supplements_and_join_receives_all(self):
        from types import SimpleNamespace
        from plane.orchestration.worker import _branch_supplements_for_target
        canvas = _canvas(approvers=[str(self.owner.id)], mode="multiple")
        canvas["nodes"].append({"id": "join", "type": "human_confirm", "data": {"name": "join"}})
        canvas["edges"].extend([{"source": "enter", "target": "join"}, {"source": "fix", "target": "join"}])
        definition = compile_graph(canvas)
        record = SimpleNamespace(node_key=CONFIRM, result={"branchSupplements": [
            {"branch": "Enter", "output": "enter only"},
            {"branch": "Fix", "output": "fix only"},
        ]})
        self.assertEqual([x["output"] for x in _branch_supplements_for_target(
            definition=definition, record=record, target_key=ENTER)], ["enter only"])
        self.assertEqual([x["output"] for x in _branch_supplements_for_target(
            definition=definition, record=record, target_key=FIX)], ["fix only"])
        join_key = next(n["key"] for n in definition["nodes"] if n["name"] == "join")
        self.assertEqual(len(_branch_supplements_for_target(
            definition=definition, record=record, target_key=join_key)), 2)

        from plane.orchestration.execution_context import build_node_prompt
        prompt = build_node_prompt(node={"key": ENTER}, issue=SimpleNamespace(name="task", description_html=""),
                                   prior_outputs=[{"node_key": CONFIRM, "output": "common",
                                                   "branchSupplements": [{"branch": "Enter", "output": "enter only"}]}])
        self.assertIn("方向「Enter」补充：enter only", prompt)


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
        response = self._answer(approval, {"decision": "rejected", "reason": "stop", "optionValue": "reject"})
        self.assertEqual(response.status_code, 200, response.content)
        result = self._record(execution, CONFIRM).result
        self.assertEqual(result["output"], "[CHOSEN]Stop")
        self.assertEqual(result["chosenOption"]["label"], "Stop")
        self.assertEqual(self._record(execution, CONFIRM).status, NodeRuntimeRecord.Status.CANCELLED)


class ContentRequiredTests(HumanNextStepTestBase):
    def _with_content_required(self):
        """历史发布快照：freeText 已从画布退役，旧执行仍须完成原约束。"""
        execution, approval, version = self._waiting(approvers=[str(self.owner.id)])
        definition = json.loads(json.dumps(version.definition))
        next(n for n in definition["nodes"] if n["key"] == CONFIRM)["freeText"] = True
        type(version).objects.filter(id=version.id).update(definition=definition)
        return execution, approval, version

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


class RosterTests(HumanNextStepTestBase):
    def test_start_rejects_a_human_approver_outside_the_team(self):
        outsider = User.objects.create_user(email="ns-x@test.io", username="ns-x")
        _version, binding, issue = self._publish(_canvas(approvers=[str(outsider.id)]))
        with self.assertRaises(TeamDomainError) as raised:
            start_execution(issue=issue, binding=binding, user_id=self.owner.id)
        self.assertEqual(raised.exception.code, "workflow_approver_not_in_team")

    def test_compiled_definition_carries_the_step_approver(self):
        version, _binding, _issue = self._publish(_canvas(approvers=[str(self.colleague.id)]))
        route = next(n for n in version.definition["nodes"] if n["key"] == ROUTE)
        self.assertTrue(route["dispatch"]["byHuman"])
        self.assertEqual(route["approverUserIds"], [str(self.colleague.id)])
