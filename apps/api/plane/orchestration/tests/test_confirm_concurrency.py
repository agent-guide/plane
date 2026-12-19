# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""True concurrent confirmation must create exactly one issue/execution."""

import threading

from django.contrib.auth import get_user_model
from django.db import close_old_connections
from django.test import Client, TransactionTestCase

from plane.db.models import Issue, Project, ProjectMember, Workspace, WorkspaceMember
from plane.orchestration import services, workflows
from plane.orchestration.models import AgentConversation, AgentMessage, WorkflowDefinition
from .canvas import CANVAS_SINGLE


class ConcurrentConfirmCardTests(TransactionTestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(email="confirm-race@test.io", username="confirm-race")
        self.workspace = Workspace.objects.create(name="confirm race", slug="confirm-race", owner=self.owner)
        WorkspaceMember.objects.create(workspace=self.workspace, member=self.owner, role=20)
        self.team = services.create_team(
            workspace_id=self.workspace.id, user_id=self.owner.id, is_admin=True, name="confirm race")
        self.agent_member = services.add_member(
            team=self.team, user_id=self.owner.id, is_admin=True, kind="agent",
            role="worker", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=self.team, user_id=self.owner.id, is_admin=True)
        self.project = Project.objects.create(
            name="confirm race", identifier="CRACE", workspace=self.workspace, created_by=self.owner)
        ProjectMember.objects.create(
            workspace=self.workspace, project=self.project, member=self.owner, role=20, is_active=True)
        workflow = WorkflowDefinition.objects.create(
            project=self.project, name="confirm race", created_by=self.owner)
        workflows.update_draft(workflow=workflow, user_id=self.owner.id, draft=CANVAS_SINGLE)
        workflows.save_draft_version(workflow=workflow, user_id=self.owner.id)
        version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=self.owner.id),
            engine_deploy_ref={})
        services.bind_project(
            project=self.project, team=self.team, user_id=self.owner.id,
            is_admin=True, workflow_version=version)
        client = Client()
        client.force_login(self.owner)
        response = client.post(
            f"/api/workspaces/{self.workspace.slug}/agent-teams/conversations/",
            {"teamId": self.team.id, "agentMemberId": self.agent_member.id},
            content_type="application/json")
        self.conversation = AgentConversation.objects.get(id=response.json()["id"])
        self.card = AgentMessage.objects.create(
            conversation=self.conversation, role=AgentMessage.Role.AGENT,
            kind=AgentMessage.Kind.CONFIRM_CARD,
            content={"text": "", "confirm": {
                "title": "one issue", "description": "race", "workflowHint": ""}})

    def test_two_concurrent_confirms_create_one_issue(self):
        barrier = threading.Barrier(2)
        results = []

        def confirm():
            close_old_connections()
            client = Client()
            client.force_login(self.owner)
            barrier.wait(timeout=10)
            response = client.post(
                f"/api/workspaces/{self.workspace.slug}/agent-teams/conversations/"
                f"{self.conversation.id}/messages/{self.card.id}/confirm/",
                {"action": "confirm", "projectId": str(self.project.id)},
                content_type="application/json")
            results.append(response.status_code)
            close_old_connections()

        threads = [threading.Thread(target=confirm) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(sorted(results), [200, 409])
        self.assertEqual(Issue.objects.filter(project=self.project, name="one issue").count(), 1)
        self.assertEqual(self.conversation.messages.filter(kind=AgentMessage.Kind.FLOW_CARD).count(), 1)
