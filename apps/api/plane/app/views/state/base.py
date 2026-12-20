# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Python imports
import json
from itertools import groupby
from collections import defaultdict

# Django imports
from django.db.utils import IntegrityError

# Third party imports
from rest_framework.response import Response
from rest_framework import status

# Module imports
from .. import BaseViewSet, BaseAPIView
from plane.app.serializers import StateSerializer
from plane.app.permissions import ROLE, allow_permission
from plane.db.models import State, StateIssueMigration
from plane.services.state import (
    RUNTIME_STATE_ROLES,
    StateConfigurationError,
    archive_state,
    delete_state,
    mark_state_default,
    migrate_state_issues,
    assign_runtime_role,
    move_runtime_role,
    rollback_state_issue_migration,
    state_references,
    state_work_items,
    update_state,
)
from plane.utils.cache import invalidate_cache


class StateViewSet(BaseViewSet):
    serializer_class = StateSerializer
    model = State

    def get_queryset(self):
        return self.filter_queryset(
            super()
            .get_queryset()
            .filter(workspace__slug=self.kwargs.get("slug"))
            .filter(project_id=self.kwargs.get("project_id"))
            .filter(
                project__project_projectmember__member=self.request.user,
                project__project_projectmember__is_active=True,
                project__archived_at__isnull=True,
            )
            .filter(is_triage=False)
            .select_related("project")
            .select_related("workspace")
            .distinct()
        )

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def retrieve(self, request, slug, project_id, pk):
        # Declared explicitly so the routed GET carries the same project-role
        # check as list() below. Without it the action is served by DRF's
        # generic retrieve mixin under the bare default permission class:
        # authenticated but not authorized. No client calls this today, but the
        # route is live and a caller is already wired up one layer away, so it
        # gets a real implementation rather than being left to fail closed.
        return super().retrieve(request, slug=slug, project_id=project_id, pk=pk)

    @allow_permission([ROLE.ADMIN])
    @invalidate_cache(path="workspaces/:slug/states/", url_params=True, user=False)
    def create(self, request, slug, project_id):
        try:
            serializer = StateSerializer(data=request.data)
            if serializer.is_valid():
                if request.data.get("external_id") in RUNTIME_STATE_ROLES:
                    exc = StateConfigurationError("state_role_reserved")
                    return Response(exc.payload(), status=exc.status)
                serializer.save(project_id=project_id)
                return Response(serializer.data, status=status.HTTP_200_OK)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        except IntegrityError as e:
            if "already exists" in str(e):
                return Response(
                    {"name": "The state name is already taken"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            raise

    @allow_permission([ROLE.ADMIN])
    def partial_update(self, request, slug, project_id, pk):
        try:
            state = self.get_queryset().get(pk=pk)
            serializer = StateSerializer(state, data=request.data, partial=True)
            if serializer.is_valid():
                state = update_state(
                    state=state,
                    data=serializer.validated_data,
                    requested_fields=request.data.keys(),
                )
                return Response(StateSerializer(state).data, status=status.HTTP_200_OK)
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        except IntegrityError as e:
            if "already exists" in str(e):
                return Response(
                    {"name": "The state name is already taken"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            raise

    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def list(self, request, slug, project_id):
        states = StateSerializer(self.get_queryset(), many=True).data
        # 状态专项设计 §3.1：设置页要能看出「哪些流程、多少工作卡正在使用」。
        from plane.services.state import state_usage
        usage = state_usage(str(project_id)) if states else {"cards": {}, "flows": {}, "steps": {}}
        for state in states:
            state_id = str(state["id"])
            state["usage"] = {
                "issue_count": usage["cards"].get(state_id, 0),
                "workflow_count": usage["flows"].get(state_id, 0),
                "step_count": usage["steps"].get(state_id, 0),
            }

        grouped_states = defaultdict(list)
        for state in states:
            grouped_states[state["group"]].append(state)

        for group, group_states in grouped_states.items():
            count = len(group_states)

            for index, state in enumerate(group_states, start=1):
                state["order"] = index / count

        grouped = request.GET.get("grouped", False)

        if grouped == "true":
            state_dict = {}
            for key, value in groupby(
                sorted(states, key=lambda state: state["group"]),
                lambda state: state.get("group"),
            ):
                state_dict[str(key)] = list(value)
            return Response(state_dict, status=status.HTTP_200_OK)

        return Response(states, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    @invalidate_cache(path="workspaces/:slug/states/", url_params=True, user=False)
    def mark_as_default(self, request, slug, project_id, pk):
        state = self.get_queryset().get(pk=pk)
        try:
            mark_state_default(state=state)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @allow_permission([ROLE.ADMIN])
    def references(self, request, slug, project_id, pk):
        state = self.get_queryset().get(pk=pk)
        return Response(state_references(state), status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    def work_items(self, request, slug, project_id, pk):
        """One page of the cards a State still holds, for the explicit migration dialog."""
        state = self.get_queryset().get(pk=pk)
        after = request.query_params.get("after")
        try:
            cursor = json.loads(after) if after else None
            if cursor is not None and not isinstance(cursor, dict):
                raise TypeError
            return Response(state_work_items(state=state, after=cursor), status=status.HTTP_200_OK)
        except (ValueError, TypeError):
            return Response(StateConfigurationError("state_issue_migration_batch_invalid").payload(), status=400)

    @allow_permission([ROLE.ADMIN])
    @invalidate_cache(path="workspaces/:slug/states/", url_params=True, user=False)
    @allow_permission([ROLE.ADMIN])
    def assign_role(self, request, slug, project_id, pk):
        """把一个缺失的流程职责指定给这个状态（状态专项设计 §11 的显式修复）。"""
        state = self.get_queryset().get(pk=pk)
        try:
            assign_runtime_role(state=state, role=str(request.data.get("role") or ""))
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response(StateSerializer(state).data, status=status.HTTP_200_OK)

    def move_role(self, request, slug, project_id, pk):
        state = self.get_queryset().get(pk=pk)
        replacement = self.get_queryset().filter(pk=request.data.get("replacement_state_id")).first()
        if replacement is None:
            return Response(
                StateConfigurationError("state_replacement_invalid").payload(),
                status=status.HTTP_409_CONFLICT,
            )
        try:
            move_runtime_role(state=state, replacement=replacement)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response({
            "source_state": StateSerializer(state).data,
            "replacement_state": StateSerializer(replacement).data,
            "issues_migrated": 0,
        })

    @allow_permission([ROLE.ADMIN])
    @invalidate_cache(path="workspaces/:slug/states/", url_params=True, user=False)
    def archive(self, request, slug, project_id, pk):
        state = self.get_queryset().get(pk=pk)
        try:
            archive_state(state=state)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response(StateSerializer(state).data, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    def migrate_issues(self, request, slug, project_id, pk):
        source = self.get_queryset().get(pk=pk)
        target = self.get_queryset().filter(pk=request.data.get("target_state_id")).first()
        if target is None:
            return Response(
                StateConfigurationError("state_replacement_invalid").payload(),
                status=status.HTTP_409_CONFLICT,
            )
        try:
            migration = migrate_state_issues(
                source=source,
                target=target,
                issue_ids=request.data.get("issue_ids") or [],
                user_id=request.user.id,
            )
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response({
            "id": str(migration.id),
            "source_state_id": str(migration.source_state_id),
            "target_state_id": str(migration.target_state_id),
            "issue_ids": migration.issue_ids,
            "rollback_url": f"/api/workspaces/{slug}/projects/{project_id}/state-migrations/{migration.id}/rollback/",
        }, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    def rollback_migration(self, request, slug, project_id, pk):
        migration = StateIssueMigration.objects.filter(
            pk=pk, project_id=project_id, workspace__slug=slug,
        ).first()
        if migration is None:
            return Response({"error": "State migration not found"}, status=status.HTTP_404_NOT_FOUND)
        try:
            result = rollback_state_issue_migration(migration=migration, user_id=request.user.id)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response(result, status=status.HTTP_200_OK)

    @allow_permission([ROLE.ADMIN])
    @invalidate_cache(path="workspaces/:slug/states/", url_params=True, user=False)
    def destroy(self, request, slug, project_id, pk):
        state = self.get_queryset().get(pk=pk)
        try:
            delete_state(state=state)
        except StateConfigurationError as exc:
            return Response(exc.payload(), status=exc.status)
        return Response(status=status.HTTP_204_NO_CONTENT)


class IntakeStateEndpoint(BaseAPIView):
    @allow_permission([ROLE.ADMIN, ROLE.MEMBER, ROLE.GUEST])
    def get(self, request, slug, project_id):
        state = State.triage_objects.filter(workspace__slug=slug, project_id=project_id).first()
        if not state:
            return Response(
                {"error": "Triage state not found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(StateSerializer(state).data, status=status.HTTP_200_OK)
