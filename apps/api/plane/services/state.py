# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.
"""Project State configuration lifecycle.

Runtime role movement, State archival and work-item migration are deliberately
separate commands. Published workflow definitions are immutable facts and are
never rewritten by this service.
"""

from __future__ import annotations

import uuid

from django.db import transaction
from django.utils import timezone

from plane.db.models import Issue, State, StateIssueMigration
from plane.db.models.state import RUNTIME_STATE_ROLES
from plane.errors import error_payload, spec

STATE_REFERENCE_FIELDS = frozenset({"issueStateId", "waitingIssueStateId", "failureIssueStateId"})
MAX_ISSUE_MIGRATION_BATCH = 100


class StateConfigurationError(RuntimeError):
    def __init__(self, code: str, message: str | None = None, *, details: dict | None = None):
        self.code = code
        self.status = spec(code).http_status
        self.details = details or {}
        super().__init__(message or spec(code).detail)

    def payload(self) -> dict:
        payload = error_payload(self.code, str(self))
        payload.update(self.details)
        return payload


def _definition_references(definition, state_id: str) -> bool:
    if isinstance(definition, dict):
        for key, value in definition.items():
            if key in STATE_REFERENCE_FIELDS and value is not None and str(value) == state_id:
                return True
            if _definition_references(value, state_id):
                return True
    elif isinstance(definition, list):
        return any(_definition_references(value, state_id) for value in definition)
    return False


def _version_reference(version) -> dict:
    return {
        "workflow_id": str(version.workflow_id),
        "workflow_name": version.workflow.name,
        "version_id": str(version.id),
        "version": version.version,
        "status": version.status,
    }


def state_references(state: State) -> dict:
    """Return all lifecycle references used by both API and UI decisions."""
    from plane.orchestration.models import WorkItemExecution, WorkflowVersion
    from plane.orchestration.execution_context import frozen_definition

    state_id = str(state.id)
    from plane.orchestration.models import ProjectTeamBinding
    published = []
    historical = 0
    versions = WorkflowVersion.objects.filter(
        workflow__project_id=state.project_id,
        status__in=[WorkflowVersion.Status.PUBLISHED, WorkflowVersion.Status.PUBLISHING],
    ).select_related("workflow").order_by("workflow__name", "workflow_id", "version")
    # 项目当前绑定的版本（和正在发布的）才会继续用到这个状态。项目已经切到新版本后，
    # 旧版本只是不可改写的历史，不再挡着归档——这正是「发布新版本并升级绑定」的出路。
    # 旧版本以后不能再被绑回来：绑定时会校验它引用的状态都还在（services._require_states_available）。
    bound_ids = set(ProjectTeamBinding.objects.filter(
        project_id=state.project_id, status=ProjectTeamBinding.Status.ACTIVE,
        workflow_version__isnull=False).values_list("workflow_version_id", flat=True))
    for version in versions:
        if _definition_references(version.definition, state_id):
            if version.status == WorkflowVersion.Status.PUBLISHING or version.id in bound_ids:
                published.append(_version_reference(version))
            else:
                historical += 1
            continue

    active = []
    executions = WorkItemExecution.objects.filter(
        issue__project_id=state.project_id,
    ).exclude(business_status__in=["completed", "failed", "cancelled"]).select_related(
        "binding__workflow_version"
    ).order_by("created_at")
    for execution in executions:
        if _definition_references(frozen_definition(execution), state_id):
            active.append({"execution_id": str(execution.id), "issue_id": str(execution.issue_id)})

    # Movable cards and every remaining reference are counted separately: archived
    # or removed work items can't be migrated, yet still keep a State from being
    # physically deleted. The UI needs both numbers to explain the outcome.
    project_states = Issue.issue_objects.filter(project_id=state.project_id, state_id=state.id)
    issue_count = project_states.count()
    archived_issue_count = max(
        Issue.all_objects.filter(project_id=state.project_id, state_id=state.id).count() - issue_count, 0
    )
    migration_count = StateIssueMigration.objects.filter(
        project_id=state.project_id,
    ).filter(models_q_source_or_target(state)).count()
    return {
        "issue_count": issue_count,
        "archived_issue_count": archived_issue_count,
        "published_workflows": published,
        "historical_workflows": historical,
        "active_executions": active,
        "migration_count": migration_count,
        "runtime_role": state.external_id if state.external_id in RUNTIME_STATE_ROLES else None,
        "is_default": state.default,
        "can_archive": not (
            state.default
            or state.external_id in RUNTIME_STATE_ROLES
            or published
            or active
        ),
        "can_delete": not (
            state.default
            or state.external_id in RUNTIME_STATE_ROLES
            or issue_count
            or archived_issue_count
            or published
            or active
            or migration_count
        ),
    }


STATE_WORK_ITEM_PAGE = 100


def state_work_items(*, state: State, after: dict | None = None) -> dict:
    """One page of the movable work items sitting in a State, oldest first.

    Migration is explicit about which cards move, so the UI lists them from here
    and hands each page to migrate_state_issues. The cursor is (sequence, id):
    sequence numbers have no database-level uniqueness, so the id breaks ties and
    no card can be skipped at a page boundary while earlier pages move away.
    """
    from django.db.models import Q

    query = Issue.issue_objects.filter(project_id=state.project_id, state_id=state.id)
    if after:
        try:
            cursor_sequence, cursor_id = int(after["sequence_id"]), uuid.UUID(str(after["id"]))
        except (KeyError, TypeError, ValueError):
            raise StateConfigurationError("state_issue_migration_batch_invalid")
        query = query.filter(
            Q(sequence_id__gt=cursor_sequence) | Q(sequence_id=cursor_sequence, id__gt=cursor_id)
        )
    rows = list(
        query.order_by("sequence_id", "id")
        .values_list("id", "sequence_id", "name")[: STATE_WORK_ITEM_PAGE + 1]
    )
    has_more = len(rows) > STATE_WORK_ITEM_PAGE
    rows = rows[:STATE_WORK_ITEM_PAGE]
    return {
        "work_items": [{"id": str(row[0]), "sequence_id": row[1], "name": row[2]} for row in rows],
        "next_cursor": {"sequence_id": rows[-1][1], "id": str(rows[-1][0])} if has_more else None,
    }


def models_q_source_or_target(state: State):
    # Kept as a function so callers cannot accidentally broaden this to all projects.
    from django.db.models import Q
    return Q(source_state_id=state.id) | Q(target_state_id=state.id)


def update_state(*, state: State, data: dict, requested_fields) -> State:
    """Apply presentation edits while rejecting lifecycle changes on generic PATCH."""
    requested = set(requested_fields)
    if state.archived_at is not None and requested.intersection(
        {"name", "description", "color", "sequence", "group", "default", "external_id", "external_source"}
    ):
        raise StateConfigurationError("state_archived")

    if "group" in requested and data.get("group", state.group) != state.group:
        raise StateConfigurationError("state_group_migration_required")

    # External identifiers of ordinary integration States stay editable as
    # before; only runtime role tags are reserved to the move-role command.
    next_external_id = data.get("external_id", state.external_id) if "external_id" in requested else state.external_id
    next_external_source = (
        data.get("external_source", state.external_source) if "external_source" in requested else state.external_source
    )
    external_changed = (
        (next_external_id or None) != (state.external_id or None)
        or (next_external_source or None) != (state.external_source or None)
    )
    if external_changed:
        if state.external_id in RUNTIME_STATE_ROLES:
            raise StateConfigurationError("state_replacement_required")
        if next_external_id in RUNTIME_STATE_ROLES:
            raise StateConfigurationError("state_role_reserved")

    if "default" in requested:
        wants_default = bool(data.get("default", False))
        if state.default and not wants_default:
            raise StateConfigurationError("state_replacement_required")
        if wants_default and not state.default:
            return mark_state_default(state=state)

    update_fields: list[str] = []
    # Presentation edits and integration identifiers are both written by this one save.
    for field in ("name", "description", "color", "sequence"):
        if field in data:
            setattr(state, field, data[field])
            update_fields.append(field)
    if external_changed:
        state.external_id = next_external_id or None
        state.external_source = next_external_source or None
        update_fields += ["external_id", "external_source"]
    if update_fields:
        # State.save derives the slug from the name; keep that existing invariant.
        update_fields.append("slug")
        state.save(update_fields=update_fields + ["updated_at"])
    return state


def mark_state_default(*, state: State) -> State:
    if state.archived_at is not None or state.deleted_at is not None:
        raise StateConfigurationError("state_archived")
    with transaction.atomic():
        locked = list(State.objects.select_for_update().filter(project_id=state.project_id).order_by("id"))
        by_id = {item.id: item for item in locked}
        current = by_id.get(state.id)
        if current is None or current.archived_at is not None:
            raise StateConfigurationError("state_archived")
        for item in locked:
            desired = item.id == state.id
            if item.default != desired:
                item.default = desired
                item.save(update_fields=["default", "updated_at"])
        state.default = True
    return state


def move_runtime_role(*, state: State, replacement: State) -> tuple[State, State]:
    """Move exactly one runtime role in a short transaction; do not move Issues."""
    with transaction.atomic():
        locked = State.objects.select_for_update().filter(
            project_id=state.project_id, id__in=[state.id, replacement.id]
        ).order_by("id")
        by_id = {item.id: item for item in locked}
        source = by_id.get(state.id)
        target = by_id.get(replacement.id)
        if source is None or target is None:
            raise StateConfigurationError("state_replacement_invalid")
        if source.id == target.id:
            raise StateConfigurationError("state_replacement_invalid")
        role = source.external_id
        if role not in RUNTIME_STATE_ROLES:
            raise StateConfigurationError("state_role_not_found")
        if source.archived_at is not None or target.archived_at is not None:
            raise StateConfigurationError("state_archived")
        if target.external_id:
            raise StateConfigurationError("state_role_conflict")
        if source.group != target.group:
            raise StateConfigurationError("state_role_group_incompatible")

        source.external_id = None
        source.external_source = None
        source.save(update_fields=["external_id", "external_source", "updated_at"])
        target.external_id = role
        target.external_source = "experts-runtime"
        target.save(update_fields=["external_id", "external_source", "updated_at"])
        state.external_id = None
        state.external_source = None
        replacement.external_id = role
        replacement.external_source = "experts-runtime"
    return source, target


ROLE_GROUPS = {
    "queued": "backlog",
    "running": "started",
    "waiting_human": "started",
    "blocked": "started",
    "completed": "completed",
    "failed": "cancelled",
    "cancelled": "cancelled",
}


def assign_runtime_role(*, state: State, role: str) -> State:
    """Give a missing runtime role to an ordinary Status (状态专项设计 §11 的显式修复).

    A project that lost a role cannot publish or start flows until the role is
    assigned again. The Status must be an ordinary one in the group the role
    belongs to; a role is never held by two Statuses at once.
    """
    with transaction.atomic():
        locked = list(State.objects.select_for_update().filter(
            project_id=state.project_id, archived_at__isnull=True, deleted_at__isnull=True))
        target = next((item for item in locked if item.id == state.id), None)
        if target is None:
            raise StateConfigurationError("state_archived")
        if role not in RUNTIME_STATE_ROLES or role not in ROLE_GROUPS:
            raise StateConfigurationError("state_role_not_found")
        if any(item.external_id == role for item in locked):
            raise StateConfigurationError("state_role_conflict")
        if target.external_id:
            raise StateConfigurationError("state_role_conflict")
        if target.group != ROLE_GROUPS[role]:
            raise StateConfigurationError("state_role_group_incompatible")
        target.external_id = role
        target.external_source = "experts-runtime"
        target.save(update_fields=["external_id", "external_source", "updated_at"])
        state.external_id = role
        state.external_source = "experts-runtime"
    return state


def state_usage(project_id: str) -> dict:
    """Per-Status usage for the settings page (状态专项设计 §3.1): how many cards, and
    how many flows with how many steps use each Status. Two queries for the whole project."""
    from collections import Counter
    from django.db.models import Count
    from plane.db.models import Issue
    from plane.orchestration.models import ProjectTeamBinding, WorkflowVersion

    cards = dict(Issue.issue_objects.filter(project_id=project_id).values_list("state_id").annotate(
        Count("id")).values_list("state_id", "id__count"))
    bound = set(ProjectTeamBinding.objects.filter(
        project_id=project_id, status=ProjectTeamBinding.Status.ACTIVE,
        workflow_version__isnull=False).values_list("workflow_version_id", flat=True))
    versions = WorkflowVersion.objects.filter(
        id__in=bound, status=WorkflowVersion.Status.PUBLISHED).select_related("workflow")
    flows: dict = {}
    steps: Counter = Counter()
    for version in versions:
        seen = set()
        for node in (version.definition or {}).get("nodes") or []:
            for field in STATE_REFERENCE_FIELDS:
                value = node.get(field)
                if value:
                    seen.add(str(value))
                    steps[str(value)] += 1
        for state_id in seen:
            flows[state_id] = flows.get(state_id, 0) + 1
    return {"cards": {str(key): value for key, value in cards.items()}, "flows": flows, "steps": dict(steps)}


def archive_state(*, state: State) -> State:
    with transaction.atomic():
        locked = State.objects.select_for_update().get(pk=state.pk)
        references = state_references(locked)
        if locked.default or locked.external_id in RUNTIME_STATE_ROLES:
            raise StateConfigurationError("state_replacement_required", details={"references": references})
        if references["published_workflows"] or references["active_executions"]:
            raise StateConfigurationError("state_workflow_referenced", details={"references": references})
        if locked.archived_at is None:
            locked.archived_at = timezone.now()
            locked.save(update_fields=["archived_at", "updated_at"])
        state.archived_at = locked.archived_at
    return state


def delete_state(*, state: State) -> None:
    references = state_references(state)
    if state.default or state.external_id in RUNTIME_STATE_ROLES:
        raise StateConfigurationError("state_replacement_required", details={"references": references})
    if not references["can_delete"]:
        raise StateConfigurationError("state_referenced", details={"references": references})
    # No reference exists: physical deletion is intentional. Soft deletion would
    # make this indistinguishable from archival and could hide historical rows.
    state.delete(soft=False)


def _reject_executions_in_progress(issue_ids: list) -> None:
    """A workflow-managed card is moved only by its execution, never in bulk."""
    from plane.orchestration.models import WorkItemExecution
    from plane.orchestration.state_machine import TERMINAL_STATUSES

    from plane.orchestration.child_issues import active_child_issue_ids
    locked = sorted(str(value) for value in (WorkItemExecution.objects.filter(
        issue_id__in=[str(value) for value in issue_ids],
    ).exclude(business_status__in=list(TERMINAL_STATUSES)).values_list("issue_id", flat=True).union(
        active_child_issue_ids().filter(issue_id__in=[str(value) for value in issue_ids]))))
    if locked:
        raise StateConfigurationError(
            "execution_state_locked",
            "Some work items are managed by an active workflow execution; finish or cancel it before moving them",
            details={"locked_issue_ids": locked},
        )


def _record_state_changes(*, issues, previous_state_ids: dict, target: State, user_id, slug: str) -> None:
    """Emit the same activity, notification and webhook events as a manual State change."""
    import json

    from django.core.serializers.json import DjangoJSONEncoder
    from django.utils import timezone
    from plane.bgtasks.issue_activities_task import issue_activity
    from plane.bgtasks.webhook_task import model_activity

    for issue in issues:
        current_instance = json.dumps(
            {"id": str(issue.id), "state": previous_state_ids[str(issue.id)],
             "state_id": previous_state_ids[str(issue.id)]},
            cls=DjangoJSONEncoder,
        )
        requested = {"state": str(target.id)}
        common = {
            "current_instance": current_instance,
            "actor_id": str(user_id) if user_id else None,
        }
        issue_activity.delay(
            type="issue.activity.updated",
            requested_data=json.dumps(requested, cls=DjangoJSONEncoder),
            issue_id=str(issue.id),
            project_id=str(target.project_id),
            epoch=int(timezone.now().timestamp()),
            notification=True,
            **common,
        )
        model_activity.delay(
            model_name="issue", model_id=str(issue.id), requested_data=requested, slug=slug, **common,
        )


def _lock_movable_issues(issue_ids: list, project_id) -> list:
    """Lock the active work items among ``issue_ids``, in a stable order.

    Scoping goes through the active-work-item manager, which joins State and
    Project; row locks are then taken on the bare table, because PostgreSQL
    refuses FOR UPDATE on the nullable side of an outer join.
    """
    active_ids = list(Issue.issue_objects.filter(
        id__in=[str(value) for value in issue_ids], project_id=project_id,
    ).order_by("id").values_list("id", flat=True))
    if not active_ids:
        return []
    return list(Issue.all_objects.select_for_update().filter(id__in=active_ids).order_by("id"))


def migrate_state_issues(*, source: State, target: State, issue_ids: list, user_id=None) -> StateIssueMigration:
    if source.id == target.id or source.project_id != target.project_id:
        raise StateConfigurationError("state_replacement_invalid")
    if target.archived_at is not None or target.deleted_at is not None:
        raise StateConfigurationError("state_archived")
    ids = list(dict.fromkeys(str(value) for value in issue_ids))
    if not ids or len(ids) > MAX_ISSUE_MIGRATION_BATCH:
        raise StateConfigurationError("state_issue_migration_batch_invalid")

    with transaction.atomic():
        issues = _lock_movable_issues(ids, source.project_id)
        if len(issues) != len(ids) or any(str(issue.state_id) != str(source.id) for issue in issues):
            raise StateConfigurationError("state_issue_migration_conflict")
        _reject_executions_in_progress(ids)
        previous_state_ids = {str(issue.id): str(issue.state_id) for issue in issues}
        migration = StateIssueMigration.objects.create(
            project_id=source.project_id,
            workspace_id=source.workspace_id,
            source_state=source,
            target_state=target,
            issue_ids=[str(issue.id) for issue in issues],
            created_by_id=user_id,
            updated_by_id=user_id,
        )
        for issue in issues:
            issue.state = target
            issue.save(update_fields=["state", "updated_at"])
        from plane.orchestration.issue_state_sync import record_status_migration
        # Written inside the transaction: an audit row only ever describes a move that happened.
        record_status_migration(
            issues=issues, previous_state_ids=previous_state_ids, target=target,
            user_id=user_id, event_id=str(migration.id))
    _record_state_changes(
        issues=issues, previous_state_ids=previous_state_ids, target=target,
        user_id=user_id, slug=source.workspace.slug,
    )
    return migration


def rollback_state_issue_migration(*, migration: StateIssueMigration, user_id=None) -> dict:
    with transaction.atomic():
        migration = StateIssueMigration.objects.select_for_update().get(pk=migration.pk)
        if migration.source_state.archived_at is not None:
            raise StateConfigurationError("state_archived")
        if migration.reverted_at is not None:
            # A second rollback could pick up cards that were moved into the target
            # State later on, so a batch is reversible exactly once.
            raise StateConfigurationError("state_issue_migration_conflict")
        ids = migration.issue_ids or []
        issues = _lock_movable_issues(ids, migration.project_id)
        by_id = {str(issue.id): issue for issue in issues}
        movable = [by_id[issue_id] for issue_id in ids
                   if issue_id in by_id and by_id[issue_id].state_id == migration.target_state_id]
        _reject_executions_in_progress([str(issue.id) for issue in movable])
        restored = []
        skipped = []
        for issue_id in ids:
            issue = by_id.get(str(issue_id))
            if issue is None or issue.state_id != migration.target_state_id:
                skipped.append(str(issue_id))
                continue
            issue.state = migration.source_state
            issue.save(update_fields=["state", "updated_at"])
            restored.append(str(issue_id))
        if migration.reverted_at is None:
            migration.reverted_at = timezone.now()
            migration.save(update_fields=["reverted_at", "updated_at"])
        if restored:
            from plane.orchestration.issue_state_sync import record_status_migration
            record_status_migration(
                issues=[by_id[issue_id] for issue_id in restored],
                previous_state_ids={issue_id: str(migration.target_state_id) for issue_id in restored},
                target=migration.source_state, user_id=user_id, event_id=f"rollback:{migration.id}")
    _record_state_changes(
        issues=movable, previous_state_ids={str(issue.id): str(migration.target_state_id) for issue in movable},
        target=migration.source_state, user_id=user_id,
        slug=migration.workspace.slug,
    )
    return {"restored_issue_ids": restored, "skipped_issue_ids": skipped}
