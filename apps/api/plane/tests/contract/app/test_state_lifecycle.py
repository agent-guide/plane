# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only

"""State lifecycle: role movement, immutable workflow refs, archival and recovery."""

import pytest
from rest_framework import status

from plane.db.models import Issue, State, StateIssueMigration
from plane.orchestration.models import (
    AgentTeam,
    ProjectTeamBinding,
    WorkflowDefinition,
    WorkflowVersion,
    WorkItemExecution,
)
from plane.services.state import (
    StateConfigurationError,
    archive_state,
    delete_state,
    migrate_state_issues,
    rollback_state_issue_migration,
    state_references,
)
from plane.tests.factories import ProjectFactory, ProjectMemberFactory


@pytest.fixture
def project(db, workspace, create_user):
    project = ProjectFactory(workspace=workspace, identifier="SL")
    ProjectMemberFactory(project=project, member=create_user, role=20)
    return project


def make_state(project, name, group="started", **kwargs):
    return State.objects.create(project=project, name=name, color="#123456", group=group, **kwargs)


def state_url(workspace, project, state, action=""):
    return f"/api/workspaces/{workspace.slug}/projects/{project.id}/states/{state.id}/{action}"


@pytest.mark.django_db
class TestStateLifecycle:
    def test_runtime_role_requires_replacement_on_delete_and_archive(
        self, session_client, workspace, project
    ):
        running = make_state(project, "In progress", external_id="running")
        for suffix in ("", "archive/"):
            response = session_client.delete(state_url(workspace, project, running)) if not suffix else session_client.post(
                state_url(workspace, project, running, suffix)
            )
            assert response.status_code == status.HTTP_409_CONFLICT, response.data
            assert response.data["code"] == "state_replacement_required"
        running.refresh_from_db()
        assert running.external_id == "running"
        assert running.archived_at is None and running.deleted_at is None

    def test_role_move_does_not_move_cards_and_archive_preserves_history(
        self, session_client, workspace, project, create_user
    ):
        running = make_state(project, "In progress", external_id="running")
        replacement = make_state(project, "Working")
        issue = Issue.objects.create(project=project, state=running, created_by=create_user)

        response = session_client.post(
            state_url(workspace, project, running, "move-role/"),
            {"replacement_state_id": str(replacement.id)},
            format="json",
        )
        assert response.status_code == status.HTTP_200_OK, response.data
        assert response.data["issues_migrated"] == 0
        running.refresh_from_db(); replacement.refresh_from_db(); issue.refresh_from_db()
        assert running.external_id is None and replacement.external_id == "running"
        assert issue.state_id == running.id

        response = session_client.post(state_url(workspace, project, running, "archive/"))
        assert response.status_code == status.HTTP_200_OK, response.data
        running.refresh_from_db(); issue.refresh_from_db()
        assert running.archived_at is not None
        assert running.deleted_at is None
        assert issue.state_id == running.id
        assert State.objects.filter(pk=running.id).exists(), "archived columns remain readable"

        # The old card can still be passively edited or moved when no execution is active.
        issue.state = replacement
        issue.save(update_fields=["state", "updated_at"])
        issue.refresh_from_db()
        assert issue.state_id == replacement.id

    def test_incompatible_role_replacement_is_atomic(self, workspace, project):
        from plane.services.state import move_runtime_role
        running = make_state(project, "In progress", external_id="running")
        wrong_group = make_state(project, "Done elsewhere", group="completed")
        with pytest.raises(StateConfigurationError) as exc:
            move_runtime_role(state=running, replacement=wrong_group)
        assert exc.value.code == "state_role_group_incompatible"
        running.refresh_from_db(); wrong_group.refresh_from_db()
        assert running.external_id == "running" and wrong_group.external_id is None

    def test_only_the_version_a_project_is_bound_to_blocks_archive(self, workspace, project, create_user):
        """A published version nobody runs any more is history, not a live reference.

        While the project is bound to it the Status cannot be archived. Once the
        project has moved to another version the Status can be retired, and the old
        version is still never rewritten — it just can't be bound again (see
        test_an_old_version_that_uses_a_retired_status_cannot_be_bound_again).
        """
        custom = make_state(project, "Review")
        workflow = WorkflowDefinition.objects.create(project=project, name="Delivery", created_by=create_user)
        definition = {"nodes": [{"key": "review", "issueStateId": str(custom.id)}]}
        version = WorkflowVersion.objects.create(
            workflow=workflow,
            version=1,
            status=WorkflowVersion.Status.PUBLISHED,
            definition=definition,
            content_hash="frozen",
        )
        references = state_references(custom)
        assert references["published_workflows"] == [] and references["historical_workflows"] == 1
        archive_state(state=custom)
        custom.refresh_from_db(); version.refresh_from_db()
        assert custom.archived_at is not None
        assert version.definition == definition, "history is kept exactly as it was published"

    def test_active_execution_reference_is_independently_visible(self, workspace, project, create_user):
        custom = make_state(project, "Review")
        issue = Issue.objects.create(project=project, created_by=create_user)
        workflow = WorkflowDefinition.objects.create(project=project, name="Delivery", created_by=create_user)
        version = WorkflowVersion.objects.create(
            workflow=workflow,
            version=1,
            status=WorkflowVersion.Status.DRAFT,
            definition={"nodes": [{"key": "review", "issueStateId": str(custom.id)}]},
        )
        team = AgentTeam.objects.create(workspace=workspace, name="Team", created_by=create_user)
        binding = ProjectTeamBinding.objects.create(project=project, team=team, workflow_version=version)
        execution = WorkItemExecution.objects.create(
            issue=issue,
            binding=binding,
            business_status="running",
            frozen_context={"workflowVersionId": str(version.id)},
        )
        with pytest.raises(StateConfigurationError) as exc:
            archive_state(state=custom)
        assert exc.value.details["references"]["active_executions"] == [
            {"execution_id": str(execution.id), "issue_id": str(issue.id)}
        ]

    def test_only_completely_unreferenced_state_is_physically_deleted(self, workspace, project, create_user):
        unused = make_state(project, "Unused", external_source="github", external_id="gh-1")
        delete_state(state=unused)
        assert not State.all_state_objects.filter(pk=unused.id).exists()

        used = make_state(project, "Used")
        Issue.objects.create(project=project, state=used, created_by=create_user)
        with pytest.raises(StateConfigurationError) as exc:
            delete_state(state=used)
        assert exc.value.code == "state_referenced"
        assert State.all_state_objects.filter(pk=used.id, archived_at__isnull=True).exists()

    def test_explicit_issue_batch_is_recoverable_without_overwriting_later_facts(
        self, workspace, project, create_user
    ):
        source = make_state(project, "Review")
        target = make_state(project, "Working")
        later = make_state(project, "Later")
        first = Issue.objects.create(project=project, state=source, created_by=create_user)
        second = Issue.objects.create(project=project, state=source, created_by=create_user)
        migration = migrate_state_issues(
            source=source, target=target, issue_ids=[first.id, second.id], user_id=create_user.id,
        )
        first.refresh_from_db(); second.refresh_from_db()
        assert first.state_id == target.id and second.state_id == target.id

        second.state = later
        second.save(update_fields=["state", "updated_at"])
        result = rollback_state_issue_migration(migration=migration)
        first.refresh_from_db(); second.refresh_from_db(); migration.refresh_from_db()
        assert result == {"restored_issue_ids": [str(first.id)], "skipped_issue_ids": [str(second.id)]}
        assert first.state_id == source.id
        assert second.state_id == later.id, "rollback must not overwrite a later user/runtime fact"
        assert migration.reverted_at is not None

    def test_migration_batch_conflict_does_not_partially_move_issues(self, workspace, project, create_user):
        source = make_state(project, "Review")
        target = make_state(project, "Working")
        other = make_state(project, "Other")
        first = Issue.objects.create(project=project, state=source, created_by=create_user)
        second = Issue.objects.create(project=project, state=other, created_by=create_user)
        with pytest.raises(StateConfigurationError) as exc:
            migrate_state_issues(source=source, target=target, issue_ids=[first.id, second.id])
        assert exc.value.code == "state_issue_migration_conflict"
        first.refresh_from_db()
        assert first.state_id == source.id
        assert StateIssueMigration.objects.count() == 0

    def _active_execution(self, project, workspace, create_user, issue):
        team = AgentTeam.objects.create(workspace=workspace, name="Team", created_by=create_user)
        binding = ProjectTeamBinding.objects.create(project=project, team=team)
        return WorkItemExecution.objects.create(issue=issue, binding=binding, business_status="running")

    def test_bulk_migration_never_moves_a_workflow_managed_card(self, workspace, project, create_user):
        source = make_state(project, "Review")
        target = make_state(project, "Working")
        managed = Issue.objects.create(project=project, state=source, created_by=create_user)
        plain = Issue.objects.create(project=project, state=source, created_by=create_user)
        self._active_execution(project, workspace, create_user, managed)
        with pytest.raises(StateConfigurationError) as exc:
            migrate_state_issues(source=source, target=target, issue_ids=[plain.id, managed.id])
        assert exc.value.code == "execution_state_locked"
        assert exc.value.details["locked_issue_ids"] == [str(managed.id)]
        managed.refresh_from_db(); plain.refresh_from_db()
        assert managed.state_id == source.id and plain.state_id == source.id
        assert StateIssueMigration.objects.count() == 0

    def test_rollback_leaves_a_card_alone_once_an_execution_owns_it(self, workspace, project, create_user):
        source = make_state(project, "Review")
        target = make_state(project, "Working")
        issue = Issue.objects.create(project=project, state=source, created_by=create_user)
        migration = migrate_state_issues(source=source, target=target, issue_ids=[issue.id])
        self._active_execution(project, workspace, create_user, issue)
        with pytest.raises(StateConfigurationError) as exc:
            rollback_state_issue_migration(migration=migration, user_id=create_user.id)
        assert exc.value.code == "execution_state_locked"
        issue.refresh_from_db(); migration.refresh_from_db()
        assert issue.state_id == target.id
        assert migration.reverted_at is None

    def test_ordinary_integration_identifier_stays_editable_but_roles_are_reserved(self, workspace, project):
        from plane.services.state import update_state
        imported = make_state(project, "Imported", external_source="github", external_id="gh-1")
        updated = update_state(
            state=imported, data={"external_id": "gh-2"}, requested_fields={"external_id"},
        )
        assert updated.external_id == "gh-2", "integration mapping keeps its legacy edit path"

        # Claiming a runtime role by PATCH would bypass the move-role command.
        with pytest.raises(StateConfigurationError) as exc:
            update_state(state=imported, data={"external_id": "running"}, requested_fields={"external_id"})
        assert exc.value.code == "state_role_reserved"
        imported.refresh_from_db()
        assert imported.external_id == "gh-2"

    def test_work_item_listing_never_skips_a_card_at_a_page_boundary(self, workspace, project, create_user):
        from unittest.mock import patch

        from plane.services import state as state_service
        from plane.services.state import state_work_items
        source = make_state(project, "Review")
        cards = [
            Issue.objects.create(project=project, state=source, created_by=create_user, name=f"card {index}")
            for index in range(3)
        ]
        # Sequence numbers carry no database uniqueness: two cards share one.
        Issue.objects.filter(id=cards[0].id).update(sequence_id=1)
        Issue.objects.filter(id=cards[1].id).update(sequence_id=1)
        Issue.objects.filter(id=cards[2].id).update(sequence_id=2)
        with patch.object(state_service, "STATE_WORK_ITEM_PAGE", 2):
            first_page = state_work_items(state=source)
            assert first_page["next_cursor"] is not None
            second_page = state_work_items(state=source, after=first_page["next_cursor"])
        assert second_page["next_cursor"] is None
        listed = [item["id"] for item in first_page["work_items"] + second_page["work_items"]]
        assert sorted(listed) == sorted(str(card.id) for card in cards)

    def test_archived_and_removed_cards_are_counted_apart_and_never_migrated(self, workspace, project, create_user):
        from django.utils import timezone

        from plane.services.state import state_references, state_work_items
        source = make_state(project, "Review")
        target = make_state(project, "Working")
        active = Issue.objects.create(project=project, state=source, created_by=create_user)
        archived = Issue.objects.create(project=project, state=source, created_by=create_user)
        Issue.objects.filter(id=archived.id).update(archived_at=timezone.now().date())
        references = state_references(source)
        assert references["issue_count"] == 1 and references["archived_issue_count"] == 1
        assert [item["id"] for item in state_work_items(state=source)["work_items"]] == [str(active.id)]
        migrate_state_issues(source=source, target=target, issue_ids=[active.id])
        archived.refresh_from_db()
        assert archived.state_id == source.id, "archived history is not touched by a migration"
        assert not state_references(source)["can_delete"], "archived history keeps the State from a physical delete"
        assert state_references(source)["can_archive"], "but the State can still be retired"

    def test_work_items_endpoint_rejects_a_malformed_cursor(self, session_client, workspace, project):
        source = make_state(project, "Review")
        response = session_client.get(
            state_url(workspace, project, source, "work-items/") + "?after=not-json"
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.data
        assert response.data["code"] == "state_issue_migration_batch_invalid"


@pytest.mark.django_db
class TestPublicStateLifecycleProtection:
    def test_public_patch_cannot_clear_role_or_change_group(self, api_key_client, workspace, project):
        running = make_state(project, "In progress", external_id="running")
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/states/{running.id}/"
        for payload, code in (
            ({"external_id": None}, "state_replacement_required"),
            ({"external_source": "other"}, "state_replacement_required"),
            ({"group": "completed"}, "state_group_migration_required"),
        ):
            response = api_key_client.patch(url, payload, format="json")
            assert response.status_code == status.HTTP_409_CONFLICT, response.data
            assert response.data["code"] == code
        running.refresh_from_db()
        assert running.external_id == "running" and running.group == "started"

    def test_public_work_item_state_edit_cannot_enter_a_workflow_entry(
        self, api_key_client, workspace, project, create_user
    ):
        """外部系统与页面遵守同一条规则：流程入口状态只能经确认后的动作进入。"""
        entry = make_state(project, "Entry")
        parked = make_state(project, "Parked", group="unstarted")
        workflow = WorkflowDefinition.objects.create(project=project, name="Delivery", created_by=create_user)
        version = WorkflowVersion.objects.create(
            workflow=workflow, version=1, status=WorkflowVersion.Status.PUBLISHED,
            definition={"nodes": [{"key": "start", "issueStateId": str(entry.id)}], "edges": []},
            content_hash="frozen",
        )
        team = AgentTeam.objects.create(workspace=workspace, name="Team", created_by=create_user)
        ProjectTeamBinding.objects.create(project=project, team=team, workflow_version=version)
        issue = Issue.objects.create(project=project, state=parked, created_by=create_user)
        url = f"/api/v1/workspaces/{workspace.slug}/projects/{project.id}/work-items/{issue.id}/"
        response = api_key_client.patch(url, {"state": str(entry.id)}, format="json")
        assert response.status_code == status.HTTP_409_CONFLICT, response.data
        assert response.data["code"] == "handoff_confirmation_required"
        issue.refresh_from_db()
        assert issue.state_id == parked.id
