# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Django imports
from django.db import transaction

# Module imports
from .base import BaseSerializer
from plane.db.models import State, StateGroup
from plane.db.models.state import RUNTIME_STATE_ROLES
from rest_framework import serializers


class StateSerializer(BaseSerializer):
    """
    Serializer for work item states with default state management.

    Handles state creation and updates including default state validation
    and automatic default state switching for workflow management.
    """

    is_archived = serializers.SerializerMethodField()
    workflow_role = serializers.SerializerMethodField()

    def validate(self, data):
        if data.get("group", None) == StateGroup.TRIAGE.value:
            raise serializers.ValidationError("Cannot create triage state")
        return data

    def get_is_archived(self, obj):
        return obj.archived_at is not None

    def get_workflow_role(self, obj):
        return obj.external_id if obj.external_id in RUNTIME_STATE_ROLES else None

    def save(self, **kwargs):
        # Clear the old default only once the new one is saved, so a failed save keeps it
        with transaction.atomic():
            state = super().save(**kwargs)
            if self.validated_data.get("default"):
                State.objects.filter(project_id=state.project_id).exclude(pk=state.pk).update(default=False)
        return state

    class Meta:
        model = State
        fields = "__all__"
        read_only_fields = [
            "id",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
            "workspace",
            "project",
            "deleted_at",
            "archived_at",
            "is_archived",
            "workflow_role",
            "slug",
        ]


class StateLiteSerializer(BaseSerializer):
    """
    Lightweight state serializer for minimal data transfer.

    Provides essential state information including visual properties
    and grouping data optimized for UI display and filtering.
    """

    class Meta:
        model = State
        fields = ["id", "name", "color", "group"]
        read_only_fields = fields
