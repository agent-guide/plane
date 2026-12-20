# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""状态专项设计逐条验收：补齐现有用例没有给出证据的行为。"""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from plane.db.models import Issue, IssueRelation, ProjectMember, State, WorkspaceMember
from .test_issue_state_policy import BoundWorkflowStateFixture


class StatusAcceptanceTests(BoundWorkflowStateFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.binding.team.created_by
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.user, role=20)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=self.user, role=20, is_active=True)
        self.parked = State.objects.create(
            project=self.project, workspace=self.workspace, name="On hold", color="#636B9E",
            group="unstarted", sequence=26000)
        self.detail_url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
                           f"/issues/{self.issue.id}/")
        self.client = Client()

    def _park(self):
        self.issue.state = self.parked
        self.issue.save(update_fields=["state", "updated_at"])

    # §10 无活动执行：Parked State 只修改状态，不自动启动
    def test_parked_state_change_starts_nothing(self):
        self._park()
        self.client.force_login(self.user)
        response = self.client.patch(self.detail_url, {"state": str(self.parked.id)}, content_type="application/json")
        self.assertIn(response.status_code, (200, 204), response.content)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id)
        from plane.orchestration.models import WorkItemExecution
        self.assertFalse(WorkItemExecution.objects.filter(issue_id=self.issue.id).exists())

    # §3.1 默认状态改名不影响默认投影
    def test_renaming_a_default_role_state_keeps_the_projection(self):
        from plane.orchestration.execution import on_engine_started, on_engine_terminal, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.models import NodeRuntimeRecord
        State.objects.filter(id=self.completed.id).update(name="已交付（已改名）")
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        # The mapped step has finished: the aggregate falls back to the renamed default.
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.SUCCESS)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="node-success")
        on_engine_terminal(execution_id=execution.id, event_id="done", engine_status="success")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.completed.id)
        self.assertEqual(self.issue.state.name, "已交付（已改名）")

    # §8.3 「等待我操作」只对候选人成立；「等待他人」对所有人成立
    def test_waiting_badge_is_viewer_specific(self):
        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import BusinessApproval, BusinessApprovalCandidate
        other = get_user_model().objects.create_user(email="other-reviewer@test.io", username="other-reviewer")
        WorkspaceMember.objects.create(workspace=self.workspace, member=other, role=15)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=other, role=15, is_active=True)
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        approval = BusinessApproval.objects.create(execution=execution, node_ref="analyze_0")
        BusinessApprovalCandidate.objects.create(approval=approval, user=self.user)

        def activity(member):
            self.client.force_login(member)
            response = self.client.get(self.detail_url)
            self.assertEqual(response.status_code, 200, response.content)
            body = response.json()
            return body["execution_active"], body["execution_waiting"], body["execution_waiting_for_user"]

        self.assertEqual(activity(self.user), (True, True, True))
        self.assertEqual(activity(other), (True, True, False), "a non-candidate waits on someone else")

    # §6 添加 Blocker：不自动改成 Blocked
    def test_adding_a_blocker_does_not_rewrite_the_state(self):
        self._park()
        blocker = Issue.objects.create(project=self.project, name="blocker", created_by=self.user)
        IssueRelation.objects.create(
            project=self.project, workspace=self.workspace,
            issue=self.issue, related_issue=blocker, relation_type="blocked_by")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id)

    # §6 自动化关闭不得改写流程在跑的工作项
    def test_auto_close_leaves_an_executing_card_alone(self):
        from plane.bgtasks.issue_automation_task import close_old_issues
        from plane.orchestration.execution import start_execution
        closed = State.objects.create(
            project=self.project, workspace=self.workspace, name="Cancelled", color="#42526E",
            group="cancelled", sequence=49000, external_id="cancelled")
        self.project.close_in = 1
        self.project.default_state = closed
        self.project.save(update_fields=["close_in", "default_state", "updated_at"])
        start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        self._park()
        # A card created before the project was governed, or after a run ended: no execution of its own.
        from plane.orchestration.signals import suppress_auto_start
        with suppress_auto_start():
            idle = Issue.objects.create(
                project=self.project, name="idle", created_by=self.user, state=self.parked)
        Issue.objects.filter(id__in=[self.issue.id, idle.id]).update(
            updated_at=timezone.now() - timedelta(days=400))
        self.project.refresh_from_db()
        close_state = self.project.default_state or State.objects.filter(group="cancelled").first()
        close_old_issues()
        self.issue.refresh_from_db()
        idle.refresh_from_db()
        self.assertNotEqual(self.issue.state_id, close_state.id, "an executing card is workflow-managed")
        self.assertEqual(idle.state_id, close_state.id)

    # §12 不批量重写现有工作卡状态
    def test_binding_a_workflow_does_not_rewrite_existing_cards(self):
        from plane.orchestration.models import IssueStatusChange
        self._park()
        # setUp already bound a published version onto a project holding this card.
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id)
        self.assertFalse(IssueStatusChange.objects.filter(issue_id=self.issue.id).exists())
