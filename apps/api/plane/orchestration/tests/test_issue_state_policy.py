# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.test import SimpleTestCase, TestCase

from plane.db.models import Issue, Project, State, Workspace
from plane.orchestration.issue_state_sync import resolve_issue_state_policy


class IssueStatePolicyTests(SimpleTestCase):
    def resolve(self, status="running", nodes=None, records=None):
        return resolve_issue_state_policy(
            business_status=status, nodes=nodes or [], records=records or [])

    def test_no_mapping_preserves_default_projection(self):
        self.assertEqual(self.resolve(), ("default", None))
        self.assertEqual(self.resolve(status="waiting_human"), ("default", None))
        self.assertEqual(self.resolve(status="completed"), ("default", None))

    def test_enter_waiting_and_failure_states(self):
        node = {"key": "a", "type": "ai", "issueStateId": "working",
                "waitingIssueStateId": "waiting", "failureIssueStateId": "attention"}
        for status, expected in (("running", "working"), ("waiting_human", "waiting"), ("failed", "attention")):
            self.assertEqual(self.resolve(nodes=[node], records=[{"node_key": "a", "status": status}]),
                             ("mapped", expected))

    def test_custom_stage_completion_returns_to_default_for_business_work(self):
        custom = {"key": "review", "type": "human_approval", "issueStateId": "reviewing"}
        worker = {"key": "work", "type": "ai"}
        self.assertEqual(self.resolve(nodes=[custom, worker], records=[
            {"node_key": "review", "status": "success"}, {"node_key": "work", "status": "running"},
        ]), ("default", None))

    def test_internal_router_does_not_move_card(self):
        custom = {"key": "review", "type": "human_approval", "issueStateId": "reviewing"}
        router = {"key": "route", "type": "condition"}
        self.assertEqual(self.resolve(nodes=[custom, router], records=[
            {"node_key": "review", "status": "success"}, {"node_key": "route", "status": "running"},
        ]), ("hold", None))

    def test_parallel_active_status_writer_is_configuration_error(self):
        nodes = [
            {"key": "a", "type": "ai", "issueStateId": "a-state"},
            {"key": "b", "type": "human_approval", "waitingIssueStateId": "b-state"},
        ]
        with self.assertRaisesRegex(ValueError, "Multiple active"):
            self.resolve(nodes=nodes, records=[
                {"node_key": "a", "status": "running"}, {"node_key": "b", "status": "waiting_human"},
            ])

    def test_failed_ancestor_does_not_conflict_with_running_successor(self):
        nodes = [
            {"key": "a", "type": "ai", "issueStateId": "a-state", "failureIssueStateId": "failed"},
            {"key": "b", "type": "ai", "issueStateId": "b-state"},
        ]
        self.assertEqual(self.resolve(nodes=nodes, records=[
            {"node_key": "a", "status": "failed"}, {"node_key": "b", "status": "running"},
        ]), ("mapped", "b-state"))

    def test_waiting_only_mapping_uses_default_until_waiting(self):
        node = {"key": "a", "type": "ai", "waitingIssueStateId": "waiting"}
        self.assertEqual(self.resolve(nodes=[node], records=[{"node_key": "a", "status": "running"}]),
                         ("default", None))
        self.assertEqual(self.resolve(nodes=[node], records=[{"node_key": "a", "status": "waiting_human"}]),
                         ("mapped", "waiting"))


class BoundWorkflowStateFixture:
    """Shared fixture (no tests): a bound project whose single entry step is mapped to
    custom Statuses for its running and waiting phases."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.orchestration import services, workflows
        from plane.orchestration.models import WorkflowDefinition
        from .canvas import CANVAS_SINGLE
        user = get_user_model().objects.create_user(email="state-projection@test.io", username="state-projection")
        self.workspace = Workspace.objects.create(name="state projection", slug="state-projection", owner=user)
        self.project = Project.objects.create(
            name="state projection", identifier="STATEP", workspace=self.workspace, created_by=user)
        self.custom = State.objects.create(
            project=self.project, workspace=self.workspace, name="Custom review", color="#123456",
            group="started", sequence=36000)
        self.waiting = State.objects.create(
            project=self.project, workspace=self.workspace, name="Waiting custom", color="#123456",
            group="started", sequence=37000)
        self.completed = State.objects.create(
            project=self.project, workspace=self.workspace, name="Done", color="#4C8A63",
            group="completed", sequence=45000, external_id="completed")
        team = services.create_team(
            workspace_id=self.workspace.id, user_id=user.id, is_admin=True, name="state projection")
        services.add_member(team=team, user_id=user.id, is_admin=True, kind="human", role="owner", user_ref=user.id)
        services.add_member(team=team, user_id=user.id, is_admin=True, kind="agent", role="worker",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=team, user_id=user.id, is_admin=True)
        graph = dict(CANVAS_SINGLE)
        graph["nodes"] = [dict(node, data=dict(
            node["data"], issueStateId=str(self.custom.id), waitingIssueStateId=str(self.waiting.id)))
            for node in graph["nodes"]]
        workflow = WorkflowDefinition.objects.create(project=self.project, name="state", created_by=user)
        workflows.update_draft(workflow=workflow, user_id=user.id, draft=graph)
        workflows.save_draft_version(workflow=workflow, user_id=user.id)
        self.version = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=user.id), engine_deploy_ref={})
        self.issue = Issue.objects.create(project=self.project, name="state issue", created_by=user)
        self.binding = services.bind_project(
            project=self.project, team=team, user_id=user.id, is_admin=True, workflow_version=self.version)


class IssueStateProjectionTests(BoundWorkflowStateFixture, TestCase):
    def test_real_execution_uses_frozen_custom_state_and_terminal_default(self):
        from plane.orchestration.execution import on_engine_started, on_engine_terminal, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.models import NodeRuntimeRecord
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        on_engine_started(execution_id=execution.id, event_id="started", engine_run_ref="run")
        execution.refresh_from_db()
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.RUNNING)
        refresh_execution_status(execution, event_id="node-start")
        self.issue.refresh_from_db(); self.assertEqual(self.issue.state_id, self.custom.id)
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.WAITING_HUMAN)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="node-wait")
        self.issue.refresh_from_db(); self.assertEqual(self.issue.state_id, self.waiting.id)
        # A later execution terminal is authoritative and returns to the default Done state.
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.SUCCESS)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="node-success")
        execution.refresh_from_db()
        on_engine_terminal(execution_id=execution.id, event_id="done", engine_status="success")
        self.issue.refresh_from_db()
        self.assertEqual(self.issue.state.group, "completed")


class IssueStatusAuditTests(BoundWorkflowStateFixture, TestCase):
    def _run_until_waiting(self):
        from plane.orchestration.execution import on_engine_started, start_execution
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.models import NodeRuntimeRecord
        # Start the card somewhere no step uses, so each projection is a real change.
        parked = State.objects.create(
            project=self.project, workspace=self.workspace, name="Parked", color="#636B9E",
            group="unstarted", sequence=26000)
        Issue.objects.filter(id=self.issue.id).update(state=parked)
        self.issue.refresh_from_db()
        execution = start_execution(issue=self.issue, binding=self.binding, user_id=self.binding.team.created_by_id)
        on_engine_started(execution_id=execution.id, event_id="evt-started", engine_run_ref="run")
        NodeRuntimeRecord.objects.create(
            execution=execution, node_key="analyze_0", status=NodeRuntimeRecord.Status.RUNNING)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="evt-node-start")
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.WAITING_HUMAN)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="evt-node-wait")
        return execution, parked

    def test_every_workflow_driven_change_records_why_it_happened(self):
        from plane.orchestration.models import IssueStatusChange
        execution, parked = self._run_until_waiting()

        first, second = list(IssueStatusChange.objects.filter(issue=self.issue).order_by("created_at"))
        # The engine started before any step was active: the default running projection.
        self.assertEqual((first.rule, first.cause, first.from_state_id), ("default", "running", str(parked.id)))
        self.assertEqual(first.event_id, "evt-started")
        # The mapped step then went waiting: same control status family, resolved through the node.
        self.assertEqual((second.rule, second.cause, second.node_key), ("mapped", "waiting_human", "analyze_0"))
        self.assertEqual(second.to_state_id, str(self.waiting.id))
        self.assertEqual(second.workflow_version_id, str(self.version.id))
        self.assertEqual(second.event_id, "evt-node-wait")
        self.assertEqual(second.execution_id, execution.id)

    def test_unchanged_state_is_not_recorded(self):
        from plane.orchestration.execution_status import refresh_execution_status
        from plane.orchestration.models import IssueStatusChange, NodeRuntimeRecord
        execution, _parked = self._run_until_waiting()
        NodeRuntimeRecord.objects.filter(execution=execution, node_key="analyze_0").update(
            status=NodeRuntimeRecord.Status.RUNNING)
        execution.refresh_from_db()
        refresh_execution_status(execution, event_id="evt-resumed")
        self.assertEqual(IssueStatusChange.objects.filter(issue=self.issue).count(), 3)
        refresh_execution_status(execution, event_id="evt-noise")
        refresh_execution_status(execution, event_id="evt-noise-again")
        self.assertEqual(IssueStatusChange.objects.filter(issue=self.issue).count(), 3)


class MissingStateRoleTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        user = get_user_model().objects.create_user(email="missing-role@test.io", username="missing-role")
        self.owner = user
        self.project = Project.objects.create(
            name="missing role", identifier="MISSR", workspace=Workspace.objects.create(
                name="missing role", slug="missing-role", owner=user), created_by=user)

    def _role_state(self, role):
        return State.objects.create(
            project=self.project, workspace=self.project.workspace, name=f"role {role}", color="#636B9E",
            group="started", external_id=role, external_source="experts-runtime")

    def test_project_without_role_tags_keeps_the_legacy_group_default(self):
        from plane.orchestration.issue_state_sync import _target_state, missing_state_roles
        backlog = State.objects.create(
            project=self.project, workspace=self.project.workspace, name="Backlog", color="#6F6F76",
            group="backlog", default=True)
        self.assertEqual(missing_state_roles(self.project.id), [])
        self.assertEqual(_target_state(str(self.project.id), "queued").id, backlog.id)

    def test_lost_role_fails_closed_instead_of_guessing(self):
        from plane.orchestration.issue_state_sync import _target_state, missing_state_roles
        running = self._role_state("running")
        State.objects.create(
            project=self.project, workspace=self.project.workspace, name="Backlog", color="#6F6F76",
            group="backlog", default=True)
        self.assertIn("queued", missing_state_roles(self.project.id))
        with self.assertRaisesRegex(ValueError, "status role is not assigned"):
            _target_state(str(self.project.id), "queued")
        self.assertEqual(_target_state(str(self.project.id), "running").id, running.id)

    def test_publishing_and_starting_are_blocked_until_the_role_is_assigned(self):
        from plane.orchestration import services, workflows
        from plane.orchestration.execution import start_execution
        from plane.orchestration.models import WorkflowDefinition
        from plane.orchestration.services import TeamDomainError
        from .canvas import CANVAS_SINGLE
        owner = self.owner
        for role in ("queued", "waiting_human", "completed", "failed", "cancelled"):
            self._role_state(role)
        State.objects.create(
            project=self.project, workspace=self.project.workspace, name="Backlog", color="#6F6F76",
            group="backlog", default=True)
        workflow = WorkflowDefinition.objects.create(project=self.project, name="gap", created_by=owner)
        workflows.update_draft(workflow=workflow, user_id=owner.id, draft=CANVAS_SINGLE)
        workflows.save_draft_version(workflow=workflow, user_id=owner.id)
        with self.assertRaises(TeamDomainError) as blocked:
            workflows.start_publish(workflow=workflow, user_id=owner.id)
        self.assertEqual(blocked.exception.code, "state_role_missing")

        self._role_state("running")
        published = workflows.finish_publish(
            version=workflows.start_publish(workflow=workflow, user_id=owner.id), engine_deploy_ref={})
        team = services.create_team(
            workspace_id=self.project.workspace_id, user_id=owner.id, is_admin=True, name="gap team")
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="human", role="owner", user_ref=owner.id)
        services.add_member(team=team, user_id=owner.id, is_admin=True, kind="agent", role="worker",
                            agent_definition_id="agent:t1:analyst")
        services.activate_team(team=team, user_id=owner.id, is_admin=True)
        binding = services.bind_project(
            project=self.project, team=team, user_id=owner.id, is_admin=True, workflow_version=published)
        # Creating a card in a bound project auto-starts it; keep this card idle so the
        # preflight of an explicit start is what gets exercised.
        from plane.orchestration.signals import suppress_auto_start
        with suppress_auto_start():
            issue = Issue.objects.create(project=self.project, name="gap card", created_by=owner)
        # The role is lost again after publication: starting must refuse rather than misplace cards.
        State.objects.filter(project=self.project, external_id="running").update(external_id=None)
        with self.assertRaises(TeamDomainError) as blocked:
            start_execution(issue=issue, binding=binding, user_id=owner.id)
        self.assertEqual(blocked.exception.code, "state_role_missing")
