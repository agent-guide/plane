# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""并行分派与多等待点的领域回归。"""
from django.test import SimpleTestCase, TransactionTestCase

from plane.orchestration.execution import on_human_handoff, on_human_resume
from plane.orchestration.execution_context import match_branch_selection
from plane.orchestration.graph_utils import nearest_redo_targets, pruned_node_keys
from plane.orchestration.models import BusinessApproval, NodeRuntimeRecord
from plane.orchestration.tests.test_execution_events import ExecutionTestBase


class ParallelHumanWaitTests(ExecutionTestBase):
    def _parallel_execution(self):
        self.version.definition = {
            "nodes": [
                {"key": "source_0", "type": "ai", "order": 0},
                {"key": "lead_1", "type": "human_approval", "order": 1},
                {"key": "customs_2", "type": "human_approval", "order": 2},
                {"key": "submit_3", "type": "ai", "order": 3},
            ],
            "edges": [
                {"source": "source_0", "target": "lead_1"},
                {"source": "source_0", "target": "customs_2"},
                {"source": "lead_1", "target": "submit_3"},
                {"source": "customs_2", "target": "submit_3"},
            ],
        }
        self.version.save(update_fields=["definition"])
        ex = self._execution()
        from plane.orchestration.execution import on_engine_started
        on_engine_started(execution_id=ex.id, event_id="start", engine_run_ref="parallel-run")
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="source_0", status=NodeRuntimeRecord.Status.SUCCESS)
        return ex

    def test_one_answer_does_not_settle_the_other_parallel_approval(self):
        ex = self._parallel_execution()
        on_human_handoff(execution_id=ex.id, event_id="h1", member=self.human_member, node_ref="lead_1")
        on_human_handoff(execution_id=ex.id, event_id="h2", member=self.human_member, node_ref="customs_2")
        self.assertEqual(BusinessApproval.objects.filter(execution=ex, result="pending").count(), 2)

        BusinessApproval.objects.filter(execution=ex, node_ref="lead_1").update(result="approved")
        resumed = on_human_resume(execution_id=ex.id, event_id="a1", node_ref="lead_1")
        self.assertEqual(resumed.business_status, "waiting_human")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="lead_1").status, "success")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="customs_2").status, "waiting_human")
        self.assertEqual(BusinessApproval.objects.filter(execution=ex, result="pending").count(), 1)

        BusinessApproval.objects.filter(execution=ex, node_ref="customs_2").update(result="approved")
        resumed = on_human_resume(execution_id=ex.id, event_id="a2", node_ref="customs_2")
        self.assertEqual(resumed.business_status, "running")
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="customs_2").status, "success")

    def test_running_agent_takes_precedence_over_parallel_human_wait(self):
        ex = self._parallel_execution()
        NodeRuntimeRecord.objects.create(
            execution=ex, node_key="submit_3", status=NodeRuntimeRecord.Status.RUNNING)
        on_human_handoff(execution_id=ex.id, event_id="h1", member=self.human_member, node_ref="lead_1")
        ex.refresh_from_db()
        self.assertEqual(ex.business_status, "running")
    def test_approval_context_excludes_unrelated_parallel_branch(self):
        from plane.orchestration.models import WorkItemArtifact
        from plane.orchestration.views import _approval_json
        ex = self._parallel_execution()
        on_human_handoff(execution_id=ex.id, event_id="h-context", member=self.human_member, node_ref="lead_1")
        for key, digest in (("source_0", "shared"), ("customs_2", "sibling")):
            WorkItemArtifact.objects.create(
                execution=ex, issue=ex.issue, content_hash=digest, version=1 if key == "source_0" else 2,
                storage_ref=f"orchestration://{ex.id}/{key}",
            )
        approval = BusinessApproval.objects.get(execution=ex, node_ref="lead_1")
        context = _approval_json(approval)["contextArtifacts"]
        self.assertEqual([item["nodeKey"] for item in context], ["source_0"])

    def test_multiple_candidates_first_answer_wins_and_other_candidate_cannot_replay(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from plane.db.models.workspace import WorkspaceMember
        from plane.orchestration import services
        User = get_user_model()
        second = User.objects.create_user(email="parallel-second@test.io", username="parallel-second")
        outsider = User.objects.create_user(email="parallel-outsider@test.io", username="parallel-outsider")
        services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                            kind="human", role="approver", user_ref=second.id)
        services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                            kind="human", role="approver", user_ref=outsider.id)
        for user in (self.human, second, outsider):
            WorkspaceMember.objects.get_or_create(workspace=self.ws, member=user, defaults={"role": 15})
        ex = self._parallel_execution()
        lead = next(n for n in self.version.definition["nodes"] if n["key"] == "lead_1")
        lead["approverUserIds"] = [str(self.human.id), str(second.id)]
        self.version.save(update_fields=["definition"])
        on_human_handoff(execution_id=ex.id, event_id="h1", member=None, node_ref="lead_1")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="lead_1")
        self.assertEqual(set(approval.candidates.values_list("user_id", flat=True)), {self.human.id, second.id})

        first = Client()
        first.force_login(self.human)
        response = first.post(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
                              {"decision": "approved"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        second_client = Client()
        second_client.force_login(second)
        response = second_client.post(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
                                      {"decision": "approved"}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="lead_1").status, "success")
        approval.refresh_from_db()
        self.assertEqual(approval.answered_by_id, self.human.id)

        outsider_client = Client()
        outsider_client.force_login(outsider)
        response = outsider_client.get(f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), [])
    def test_shared_ancestor_reject_resets_other_branch_and_defers_terminal(self):
        from unittest.mock import Mock, patch
        from plane.orchestration.execution import on_engine_terminal, on_human_redo
        from plane.orchestration.reruns import handle_rerun, rerun_blocks_node
        ex = self._parallel_execution()
        on_human_handoff(execution_id=ex.id, event_id="h1", member=self.human_member, node_ref="lead_1")
        on_human_handoff(execution_id=ex.id, event_id="h2", member=self.human_member, node_ref="customs_2")
        for key in ("lead_1", "customs_2", "submit_3"):
            NodeRuntimeRecord.objects.filter(execution=ex, node_key=key).update(status="success")
        on_human_redo(execution_id=ex.id, node_ref="lead_1", feedback="redo source", event_id="reject-lead")
        operation = ex.reruns.get()
        self.assertEqual(set(operation.affected_node_keys), {"source_0", "lead_1", "customs_2", "submit_3"})
        self.assertTrue(all(r.status == "pending" for r in ex.node_records.filter(
            node_key__in=operation.affected_node_keys)))
        self.assertEqual(BusinessApproval.objects.get(execution=ex, node_ref="customs_2").result, "superseded")
        self.assertTrue(rerun_blocks_node(ex, "customs_2"))
        on_engine_terminal(execution_id=ex.id, event_id="old-terminal", engine_status="success")
        ex.refresh_from_db()
        self.assertNotEqual(ex.business_status, "completed")

        engine = Mock()
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=engine):
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)
        self.assertFalse(rerun_blocks_node(ex, "customs_2"))

    def test_clear_failure_retries_with_new_idempotency_key(self):
        from unittest.mock import Mock, patch
        from plane.orchestration.execution import on_human_redo
        from plane.orchestration.reruns import handle_rerun
        from .conftest import DEFERRED
        ex = self._parallel_execution()
        on_human_handoff(execution_id=ex.id, event_id="h1", member=self.human_member, node_ref="lead_1")
        on_human_redo(execution_id=ex.id, node_ref="lead_1", feedback="retry clear", event_id="reject-clear")
        operation = ex.reruns.get()
        engine = Mock()
        engine.rerun_subgraph.side_effect = [RuntimeError("temporary"), {"cleared": 1}]
        with patch("plane.orchestration.worker.airflow_client_from_env", return_value=engine):
            handle_rerun(operation.id)
            operation.refresh_from_db()
            self.assertEqual(operation.status, "pending")
            self.assertIn(f"rerun:{operation.id}:1", DEFERRED)
            handle_rerun(operation.id)
        operation.refresh_from_db()
        self.assertEqual(operation.status, "ready", operation.error)
        self.assertEqual(operation.attempts, 2)
    def test_ambiguous_reject_requires_target_and_does_not_settle_approval(self):
        from django.test import Client
        from plane.db.models.workspace import WorkspaceMember
        WorkspaceMember.objects.get_or_create(workspace=self.ws, member=self.human, defaults={"role": 15})
        ex = self._parallel_execution()
        self.version.definition = {
            "nodes": [
                {"key": "left_0", "type": "ai", "order": 0},
                {"key": "right_1", "type": "ai", "order": 1},
                {"key": "join_2", "type": "human_approval", "order": 2},
            ],
            "edges": [{"source": "left_0", "target": "join_2"},
                      {"source": "right_1", "target": "join_2"}],
        }
        self.version.save(update_fields=["definition"])
        NodeRuntimeRecord.objects.create(execution=ex, node_key="left_0", status="success")
        NodeRuntimeRecord.objects.create(execution=ex, node_key="right_1", status="success")
        on_human_handoff(execution_id=ex.id, event_id="join", member=self.human_member, node_ref="join_2")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="join_2")
        client = Client()
        client.force_login(self.human)
        url = f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/"
        response = client.post(url, {"decision": "rejected", "reason": "redo"}, content_type="application/json")
        self.assertEqual(response.status_code, 409, response.content)
        self.assertEqual(response.json()["code"], "redo_target_required")
        self.assertEqual({c["key"] for c in response.json()["candidates"]}, {"left_0", "right_1"})
        approval.refresh_from_db()
        self.assertEqual(approval.result, "pending")

        response = client.post(url, {"decision": "rejected", "reason": "redo left",
                                     "targetNodeRef": "left_0"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        operation = ex.reruns.get()
        self.assertEqual(operation.target_node_key, "left_0")
        self.assertEqual(set(operation.affected_node_keys), {"left_0", "join_2"})
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=ex, node_key="right_1").status, "success")
    def test_stale_sensor_failure_cannot_fail_new_attempt(self):
        import os
        from django.test import Client
        ex = self._parallel_execution()
        ex.refresh_from_db()
        record = NodeRuntimeRecord.objects.create(
            execution=ex, node_key="lead_1", status="running", engine_token="new-token")
        os.environ["ORCHESTRATION_INTERNAL_TOKEN"] = "parallel-token"
        client = Client()
        url = f"/api/internal/workflow-runs/{ex.engine_run_ref}/nodes/lead_1/fail/"
        response = client.post(url, {
            "eventId": "sensor-fail:old", "engineToken": "old-token",
            "result": {"error": "old failure"},
        }, content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="parallel-token")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["reason"], "stale_engine_token")
        record.refresh_from_db()
        self.assertEqual(record.status, "running")
        response = client.post(url, {
            "eventId": "sensor-fail:new", "engineToken": "new-token",
            "result": {"error": "current failure"},
        }, content_type="application/json", HTTP_X_ORCHESTRATION_TOKEN="parallel-token")
        self.assertEqual(response.status_code, 200, response.content)
        record.refresh_from_db()
        self.assertEqual(record.status, "failed")

    def test_parallel_identical_outputs_register_one_artifact(self):
        from plane.orchestration.models import WorkItemArtifact
        from plane.orchestration.worker import _register_artifact
        ex = self._parallel_execution()
        _register_artifact(execution=ex, node_key="a_0", reply="same output")
        _register_artifact(execution=ex, node_key="b_1", reply="same output")
        self.assertEqual(WorkItemArtifact.objects.filter(execution=ex).count(), 1)

    def test_parallel_assignee_projection_preserves_manual_assignee(self):
        from plane.db.models.issue import IssueAssignee
        from plane.orchestration.execution_members import active_members_json, sync_execution_assignees
        ex = self._parallel_execution()
        self.version.definition = {
            "nodes": [
                {"key": "a_0", "type": "ai", "order": 0, "expertId": "agent:t:a"},
                {"key": "b_1", "type": "ai", "order": 1, "expertId": "agent:t:b"},
            ],
            "edges": [],
        }
        self.version.save(update_fields=["definition"])
        for key in ("a_0", "b_1"):
            NodeRuntimeRecord.objects.create(execution=ex, node_key=key, status="running")
        manual = IssueAssignee.objects.create(
            issue=ex.issue, assignee=self.human, project_id=ex.issue.project_id)
        sync_execution_assignees(ex)
        self.assertEqual({m["id"] for m in active_members_json(ex)}, {"agent:t:a", "agent:t:b"})
        self.assertEqual(IssueAssignee.objects.filter(issue=ex.issue, assignee__is_bot=True).count(), 2)
        NodeRuntimeRecord.objects.filter(execution=ex, node_key="a_0").update(status="success")
        sync_execution_assignees(ex)
        self.assertEqual(IssueAssignee.objects.filter(issue=ex.issue, assignee__is_bot=True).count(), 1)
        self.assertTrue(IssueAssignee.objects.filter(pk=manual.pk).exists())
        sync_execution_assignees(ex, terminal=True)
        self.assertFalse(IssueAssignee.objects.filter(issue=ex.issue, assignee__is_bot=True).exists())
        self.assertTrue(IssueAssignee.objects.filter(pk=manual.pk).exists())
    def test_admin_can_replace_unavailable_candidates_with_audit(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        from plane.orchestration import services
        second = get_user_model().objects.create_user(
            email="candidate-replacement@test.io", username="candidate-replacement")
        services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                            kind="human", role="approver", user_ref=second.id)
        ex = self._parallel_execution()
        on_human_handoff(execution_id=ex.id, event_id="h1", member=self.human_member, node_ref="lead_1")
        approval = BusinessApproval.objects.get(execution=ex, node_ref="lead_1")
        client = Client()
        client.force_login(self.owner)
        response = client.patch(
            f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{approval.id}/",
            {"candidateUserIds": [str(second.id)]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual([c["id"] for c in response.json()["candidates"]], [str(second.id)])
        approval.refresh_from_db()
        self.assertEqual(approval.candidate_history[-1]["current"], [str(second.id)])
        self.assertEqual(approval.candidate_history[-1]["previous"], [str(self.human.id)])

    def test_human_node_without_any_possible_responder_fails_preflight(self):
        from plane.orchestration import services
        from plane.orchestration.services import TeamDomainError, _validate_version_roster
        team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id,
                                    is_admin=True, name="agent-only-preflight")
        services.add_member(team=team, user_id=self.owner.id, is_admin=True,
                            kind="agent", role="agent", agent_definition_id="agent:t:only")
        self.version.definition = {
            "nodes": [{"key": "human_0", "type": "human_approval"}], "edges": []}
        with self.assertRaises(TeamDomainError) as caught:
            _validate_version_roster(self.version, team)
        self.assertEqual(caught.exception.code, "workflow_approver_unavailable")


class ConcurrentCandidateAnswerTests(TransactionTestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from plane.db.models.issue import Issue
        from plane.db.models.project import Project
        from plane.db.models.workspace import Workspace, WorkspaceMember
        from plane.orchestration import services
        from plane.orchestration.models import WorkflowDefinition, WorkflowVersion, WorkItemExecution
        User = get_user_model()
        self.owner = User.objects.create_user(email="cc-owner@test.io", username="cc-owner")
        self.first = User.objects.create_user(email="cc-first@test.io", username="cc-first")
        self.second = User.objects.create_user(email="cc-second@test.io", username="cc-second")
        self.ws = Workspace.objects.create(name="ccws", slug="ccws-orch", owner=self.owner)
        for user in (self.first, self.second):
            WorkspaceMember.objects.create(workspace=self.ws, member=user, role=15)
        self.project = Project.objects.create(name="ccp", identifier="CCORCH", workspace=self.ws, created_by=self.owner)
        self.team = services.create_team(workspace_id=self.ws.id, user_id=self.owner.id, is_admin=True, name="并发团队")
        for user in (self.first, self.second):
            services.add_member(team=self.team, user_id=self.owner.id, is_admin=True, kind="human", role="approver", user_ref=user.id)
        services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                            kind="agent", role="worker", agent_definition_id="agent:t1:analyst")
        services.activate_team(team=self.team, user_id=self.owner.id, is_admin=True)
        self.workflow = WorkflowDefinition.objects.create(project=self.project, name="并发流程", created_by=self.owner)
        self.version = WorkflowVersion.objects.create(workflow=self.workflow, version=1, status="published", definition={
            "nodes": [{"key": "analyze_0", "type": "ai", "name": "分析", "expertId": "agent:t1:analyst", "order": 0},
                      {"key": "confirm_1", "type": "human_approval", "name": "确认", "order": 1}],
            "edges": [{"source": "analyze_0", "target": "confirm_1"}],
        })
        self.issue = Issue.objects.create(project=self.project, name="并发工作项", created_by=self.owner)
        self.binding = services.bind_project(project=self.project, team=self.team, user_id=self.owner.id,
                                             is_admin=True, workflow_version=self.version)
        self.ex = WorkItemExecution.objects.create(issue=self.issue, binding=self.binding, business_status="waiting_human")
        NodeRuntimeRecord.objects.create(execution=self.ex, node_key="analyze_0", status="success")
        NodeRuntimeRecord.objects.create(execution=self.ex, node_key="confirm_1", status="waiting_human")
        self.approval = BusinessApproval.objects.create(execution=self.ex, node_ref="confirm_1", question="确认？")
        from plane.orchestration.models import BusinessApprovalCandidate
        BusinessApprovalCandidate.objects.bulk_create([
            BusinessApprovalCandidate(approval=self.approval, user=self.first),
            BusinessApprovalCandidate(approval=self.approval, user=self.second),
        ])

    def test_concurrent_branch_attachment_mounts_are_merged_under_the_approval_lock(self):
        import threading
        from django.core.files.base import ContentFile
        from django.core.files.storage import default_storage
        from django.db import close_old_connections
        from django.test import Client
        from plane.db.models import FileAsset
        # 给确认节点补一条人工选路内部节点，使 Enter 成为合法方向。
        definition = dict(self.version.definition)
        definition["nodes"] = [*definition["nodes"], {
            "key": "route_2", "type": "condition", "name": "route", "byHuman": True,
        }, {"key": "after_3", "type": "human_approval", "name": "after", "order": 3}]
        definition["edges"] = [*definition["edges"],
                               {"source": "confirm_1", "target": "route_2"},
                               {"source": "route_2", "target": "after_3", "label": "Enter"}]
        self.version.definition = definition
        self.version.save(update_fields=["definition"])
        assets = [FileAsset.objects.create(
            workspace=self.ws, user=self.owner,
            asset=default_storage.save(f"branch-race-{self.approval.id}-{index}.txt", ContentFile(b"x")),
            attributes={"name": f"{index}.txt"}, size=1, is_uploaded=True) for index in (1, 2)]
        barrier = threading.Barrier(2)
        results = []
        results_lock = threading.Lock()
        def mount(user, asset):
            close_old_connections()
            client = Client()
            client.force_login(user)
            barrier.wait(timeout=10)
            try:
                response = client.post(
                    f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{self.approval.id}/attachments/",
                    {"asset_id": str(asset.id), "branch": "Enter"}, content_type="application/json")
                with results_lock:
                    results.append(response.status_code)
            finally:
                close_old_connections()
        threads = [threading.Thread(target=mount, args=(user, asset))
                   for user, asset in zip((self.first, self.second), assets)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(results, [200, 200])
        self.approval.refresh_from_db()
        draft = next(item for item in self.approval.branch_supplements if item["branch"] == "Enter")
        self.assertEqual(set(draft["attachmentIds"]), {str(asset.id) for asset in assets})

    def _race(self, decisions):
        import threading
        from django.db import close_old_connections
        from django.test import Client
        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()
        def answer(user, decision):
            close_old_connections()
            client = Client(); client.force_login(user)
            barrier.wait(timeout=10)
            try:
                response = client.post(
                    f"/api/workspaces/{self.ws.slug}/agent-teams/approvals/{self.approval.id}/",
                    {"decision": decision, "reason": user.username, "redoAction": "redo_content"},
                    content_type="application/json",
                )
                with lock: results.append(response.status_code)
            finally:
                close_old_connections()
        threads = [threading.Thread(target=answer, args=(user, decision))
                   for user, decision in zip((self.first, self.second), decisions)]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=30)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(sorted(results), [200, 409])
        self.approval.refresh_from_db()
        self.assertIn(self.approval.answered_by_id, (self.first.id, self.second.id))

    def test_two_simultaneous_answers_have_exactly_one_winner(self):
        self._race(("approved", "approved"))
        self.assertEqual(NodeRuntimeRecord.objects.get(execution=self.ex, node_key="confirm_1").status, "success")

    def test_approve_and_reject_cannot_overwrite_each_other(self):
        self._race(("approved", "rejected"))
        self.assertIn(self.approval.result, ("approved", "rejected"))
        if self.approval.result == "approved":
            self.assertEqual(NodeRuntimeRecord.objects.get(execution=self.ex, node_key="confirm_1").status, "success")
            self.assertFalse(self.ex.reruns.exists())
        else:
            self.assertTrue(self.ex.reruns.exists())
    def test_custom_terminal_option_cannot_overwrite_approval(self):
        options = [{"label": "Stop", "value": "reject", "terminal": True}]
        self.version.definition["nodes"][1]["options"] = options
        self.version.save(update_fields=["definition"])
        self.approval.options = options
        self.approval.save(update_fields=["options"])
        self._race(("approved", "rejected"))
        self.assertIn(self.approval.result, ("approved", "rejected"))


class QueueTimingTests(SimpleTestCase):
    def test_only_dispatched_executor_wait_is_timed(self):
        from datetime import timedelta
        from types import SimpleNamespace
        from django.utils import timezone
        from plane.orchestration.views import _executor_queue_seconds
        now = timezone.now()
        for status in ("pending", "waiting_human"):
            record = SimpleNamespace(status=status, round_started_at=None, updated_at=now - timedelta(seconds=120))
            self.assertIsNone(_executor_queue_seconds(record, now))
        running = SimpleNamespace(status="running", round_started_at=None, updated_at=now - timedelta(seconds=120))
        self.assertEqual(_executor_queue_seconds(running, now), 120)
        started = SimpleNamespace(status="running", round_started_at=now, updated_at=now - timedelta(seconds=120))
        self.assertIsNone(_executor_queue_seconds(started, now))


class BranchSelectionTests(SimpleTestCase):
    def test_multiple_selection_is_strict_and_deduplicated(self):
        labels = ["货代", "关务", "仓储"]
        self.assertEqual(match_branch_selection('["货代", "关务", "货代"]', labels, "multiple"), ["货代", "关务"])
        self.assertEqual(match_branch_selection('结果：\n["货代"]', labels, "multiple"), ["货代"])
        self.assertIsNone(match_branch_selection("货代、关务", labels, "multiple"))
        self.assertIsNone(match_branch_selection("[]", labels, "multiple"))
        self.assertIsNone(match_branch_selection('["不存在"]', labels, "multiple"))
        self.assertIsNone(match_branch_selection('["货代", 1]', labels, "multiple"))

    def test_inclusive_choice_prunes_only_unselected_reachability(self):
        definition = {
            "nodes": [{"key": k, "type": "condition" if k == "c" else "ai"} for k in ("c", "a", "b", "d", "j")],
            "edges": [
                {"source": "c", "target": "a", "label": "A"},
                {"source": "c", "target": "b", "label": "B"},
                {"source": "c", "target": "d", "label": "C"},
                {"source": "a", "target": "j"}, {"source": "b", "target": "j"},
                {"source": "d", "target": "j"},
            ],
        }
        self.assertEqual(pruned_node_keys(definition, {"c": ["A", "B"]}), {"d"})
        self.assertEqual(pruned_node_keys(definition, {"c": ["A", "bad"]}), set())

    def test_nearest_redo_target_is_deterministic_per_upstream_path(self):
        definition = {
            "nodes": [
                {"key": "root", "type": "ai", "order": 0},
                {"key": "left", "type": "ai", "order": 1},
                {"key": "right", "type": "ai", "order": 2},
                {"key": "join", "type": "human_approval", "order": 3},
            ],
            "edges": [
                {"source": "root", "target": "left"}, {"source": "root", "target": "right"},
                {"source": "left", "target": "join"}, {"source": "right", "target": "join"},
            ],
        }
        self.assertEqual([n["key"] for n in nearest_redo_targets(definition, "join", {"ai"})], ["left", "right"])
        self.assertEqual([n["key"] for n in nearest_redo_targets(definition, "left", {"ai"})], ["root"])
