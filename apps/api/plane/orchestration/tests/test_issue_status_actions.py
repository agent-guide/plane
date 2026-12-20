# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.test import Client, TestCase
from django.utils import timezone

from plane.db.models import Issue, ProjectMember, State, WorkspaceMember
from .test_issue_state_policy import BoundWorkflowStateFixture


class IssueStatusActionTests(BoundWorkflowStateFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.binding.team.created_by
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.user, role=20)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=self.user, role=20, is_active=True)
        # An ordinary Status no workflow step starts from.
        self.parked = State.objects.create(
            project=self.project, workspace=self.workspace, name="On hold", color="#636B9E",
            group="unstarted", sequence=26000)
        self.client = Client()
        self.client.force_login(self.user)
        self.url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
                    f"/work-items/{self.issue.id}/status-actions/")
        self.issue_url = (f"/api/workspaces/{self.workspace.slug}/projects/{self.project.id}"
                          f"/issues/{self.issue.id}/")

    def test_entry_action_targets_node_and_replays_request_key(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        action = response.json()["actions"][0]
        self.assertEqual(action["kind"], "start_execution")
        self.assertEqual(action["targetNodeKey"], "analyze_0")
        self.assertEqual(action["targetStateId"], str(self.custom.id))
        self.assertEqual(action["stepName"], "analyze")
        self.assertFalse(action["resumesIncompleteRun"])
        response = self.client.post(
            self.url, {"actionId": action["id"], "requestKey": "same-entry-request"},
            content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        execution_id = response.json()["executionId"]
        replay = self.client.post(
            self.url, {"actionId": action["id"], "requestKey": "same-entry-request"},
            content_type="application/json")
        self.assertEqual(replay.status_code, 201, replay.content)
        self.assertEqual(replay.json()["executionId"], execution_id)
        # The key stays attached to the execution for audit and later replays.
        from plane.orchestration.models import WorkItemExecution
        execution = WorkItemExecution.objects.get(id=execution_id)
        self.assertEqual(execution.frozen_context["statusActionKey"], "same-entry-request")

    def test_active_waits_expose_approval_not_start_or_done(self):
        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import BusinessApproval
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        approval = BusinessApproval.objects.create(execution=execution, node_ref="analyze_0")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(str(execution.id), response.json()["executionId"])
        self.assertEqual(response.json()["actions"], [{
            "id": f"approval:{approval.id}", "kind": "approval", "approvalId": str(approval.id),
            "nodeKey": "analyze_0", "label": "Answer approval",
        }])

    def test_plain_state_edit_cannot_enter_a_workflow_entry(self):
        """Moving a card onto an entry Status means starting work, which needs the
        confirmed action; an ordinary Status keeps its passive edit on every surface."""
        # Start from an ordinary Status so the move onto the entry is a real change.
        self.issue.state = self.parked
        self.issue.save(update_fields=["state", "updated_at"])
        response = self.client.patch(
            self.issue_url, {"state": str(self.custom.id)}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "handoff_confirmation_required")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, self.parked.id, "a rejected move leaves the card where it was")

        other = State.objects.create(
            project=self.project, workspace=self.workspace, name="In review", color="#636B9E",
            group="started", sequence=39000)
        response = self.client.patch(
            self.issue_url, {"state": str(other.id)}, content_type="application/json")
        self.assertIn(response.status_code, (200, 204), response.content)
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state_id, other.id)

    def test_archived_work_item_offers_no_action(self):
        Issue.objects.filter(id=self.issue.id).update(archived_at=timezone.now())
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["actions"], [])

    def test_entry_action_reports_when_it_resumes_an_incomplete_run(self):
        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import NodeRuntimeRecord, WorkItemExecution
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.user.id)
        WorkItemExecution.objects.filter(id=execution.id).update(business_status="failed", completed_at=timezone.now())
        # No finished step to inherit from: a new run really starts at the entry.
        self.assertFalse(self.client.get(self.url).json()["actions"][0]["resumesIncompleteRun"])
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.SUCCESS, attempt=1)
        self.assertTrue(self.client.get(self.url).json()["actions"][0]["resumesIncompleteRun"])
