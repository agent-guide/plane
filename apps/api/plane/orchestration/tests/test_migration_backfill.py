# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""0026→0033 带数据迁移：旧审批可答人、运行时负责人及终态节点收口。"""

import hashlib

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings

from plane.db.models import Issue, Project, Workspace
from plane.orchestration import services
from plane.orchestration.models import (
    AgentTeamMember, BusinessApproval, BusinessApprovalCandidate, WorkItemExecution,
    WorkflowDefinition, WorkflowVersion,
)

LATEST = ("orchestration", "0037_businessapproval_branch_supplements")
OLD = ("orchestration", "0026_directcallcredential_shared_per_application")
TARGET = LATEST


@override_settings(MIGRATION_MODULES={})
class ProductionDataMigrationTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        User = get_user_model()
        self.owner = User.objects.create_user(email="migration-owner@test.io", username="migration-owner")
        self.human = User.objects.create_user(email="migration-human@test.io", username="migration-human")
        self.workspace = Workspace.objects.create(name="Migration", slug="migration-orch", owner=self.owner)
        self.project = Project.objects.create(name="Migration", identifier="MIGR", workspace=self.workspace, created_by=self.owner)
        self.team = services.create_team(workspace_id=self.workspace.id, user_id=self.owner.id, is_admin=True, name="迁移团队")
        self.human_member = services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                                                kind="human", role="approver", user_ref=self.human.id)
        self.agent_member = services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                                                kind="agent", role="worker", agent_definition_id="agent:t:worker")
        services.activate_team(team=self.team, user_id=self.owner.id, is_admin=True)
        self.workflow = WorkflowDefinition.objects.create(project=self.project, name="迁移", created_by=self.owner)
        self.version = WorkflowVersion.objects.create(workflow=self.workflow, version=1, status="published")
        self.issue = Issue.objects.create(project=self.project, name="迁移工作项", created_by=self.owner)
        self.binding = services.bind_project(project=self.project, team=self.team, user_id=self.owner.id,
                                             is_admin=True, workflow_version=self.version)
        self.human_execution = WorkItemExecution.objects.create(issue=self.issue, binding=self.binding)
        agent_issue = Issue.objects.create(project=self.project, name="迁移 Agent 工作项", created_by=self.owner)
        self.agent_execution = WorkItemExecution.objects.get(issue=agent_issue)
        self.assigned = BusinessApproval.objects.create(execution=self.human_execution, node_ref="confirm")
        self.unassigned = BusinessApproval.objects.create(execution=self.human_execution, node_ref="other")
        digest = hashlib.sha256(b"agent:t:worker").hexdigest()[:12]
        self.bot = User.objects.create_user(email=f"agent-{digest}@runtime.local", username=f"agent-{digest}", is_bot=True)

    def tearDown(self):
        MigrationExecutor(connection).migrate([LATEST])
        super().tearDown()

    def test_old_assignees_and_current_members_survive_schema_change(self):
        executor = MigrationExecutor(connection)
        recorder = executor.recorder
        applied = set(recorder.applied_migrations())
        for migration in executor.loader.graph.nodes:
            if migration not in applied:
                recorder.record_applied(*migration)
        # Rebuild the loader after recording the current-schema baseline. The
        # original loader caches the initially empty applied-migration set on a
        # fresh CI database and would otherwise try to recreate existing tables.
        executor = MigrationExecutor(connection)
        executor.migrate([OLD])
        old_apps = executor.loader.project_state([OLD]).apps
        old_approval = old_apps.get_model("orchestration", "BusinessApproval")
        old_execution = old_apps.get_model("orchestration", "WorkItemExecution")
        old_approval.objects.filter(id=self.assigned.id).update(assignee_id=self.human.id)
        old_execution.objects.filter(id=self.human_execution.id).update(
            current_member_id=self.human_member.id, business_status="cancelled")
        old_execution.objects.filter(id=self.agent_execution.id).update(current_member_id=self.agent_member.id)
        old_node = old_apps.get_model("orchestration", "NodeRuntimeRecord")
        stale_node = old_node.objects.create(
            execution_id=self.human_execution.id, node_key="legacy_wait", status="waiting_human", attempt=1)

        executor = MigrationExecutor(connection)
        executor.migrate([TARGET])

        assert BusinessApprovalCandidate.objects.get(approval=self.assigned).user_id == self.human.id
        assert not BusinessApprovalCandidate.objects.filter(approval=self.unassigned).exists()
        self.human_execution.refresh_from_db()
        self.agent_execution.refresh_from_db()
        assert self.human_execution.projected_assignee_ids == [str(self.human.id)]
        assert self.agent_execution.projected_assignee_ids == [str(self.bot.id)]
        from plane.orchestration.models import NodeRuntimeRecord
        assert NodeRuntimeRecord.objects.get(id=stale_node.id).status == NodeRuntimeRecord.Status.CANCELLED
