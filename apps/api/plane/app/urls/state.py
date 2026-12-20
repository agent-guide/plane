# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path


from plane.app.views import StateViewSet, IntakeStateEndpoint


urlpatterns = [
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/",
        StateViewSet.as_view({"get": "list", "post": "create"}),
        name="project-states",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/",
        StateViewSet.as_view({"get": "retrieve", "patch": "partial_update", "delete": "destroy"}),
        name="project-state",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/intake-state/",
        IntakeStateEndpoint.as_view(),
        name="intake-state",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/mark-default/",
        StateViewSet.as_view({"post": "mark_as_default"}),
        name="project-state",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/references/",
        StateViewSet.as_view({"get": "references"}),
        name="project-state-references",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/work-items/",
        StateViewSet.as_view({"get": "work_items"}),
        name="project-state-work-items",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/move-role/",
        StateViewSet.as_view({"post": "move_role"}),
        name="project-state-move-role",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/assign-role/",
        StateViewSet.as_view({"post": "assign_role"}),
        name="project-state-assign-role",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/archive/",
        StateViewSet.as_view({"post": "archive"}),
        name="project-state-archive",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/states/<uuid:pk>/migrate-issues/",
        StateViewSet.as_view({"post": "migrate_issues"}),
        name="project-state-migrate-issues",
    ),
    path(
        "workspaces/<str:slug>/projects/<uuid:project_id>/state-migrations/<uuid:pk>/rollback/",
        StateViewSet.as_view({"post": "rollback_migration"}),
        name="project-state-migration-rollback",
    ),
]
