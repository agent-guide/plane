# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

# Module imports
from .base import BaseSerializer
from rest_framework import serializers

from plane.db.models import State, StateGroup


class StateSerializer(BaseSerializer):
    order = serializers.FloatField(required=False)
    # The execution status this State carries for team workflows, if any. The UI
    # explains "hand this status over" from it; the raw external tag stays internal.
    workflow_role = serializers.SerializerMethodField()

    class Meta:
        model = State
        fields = [
            "id",
            "project_id",
            "workspace_id",
            "name",
            "color",
            "group",
            "default",
            "description",
            "sequence",
            "archived_at",
            "is_archived",
            "workflow_role",
            "order",
        ]
        # Defaults only change through mark_as_default, which also clears the old one
        read_only_fields = ["workspace", "project", "default", "archived_at", "is_archived", "workflow_role"]

    def get_workflow_role(self, obj):
        from plane.db.models.state import RUNTIME_STATE_ROLES

        return obj.external_id if obj.external_id in RUNTIME_STATE_ROLES else None

    def validate(self, attrs):
        if attrs.get("group") == StateGroup.TRIAGE.value:
            raise serializers.ValidationError("Cannot create triage state")
        return attrs


class StateLiteSerializer(BaseSerializer):
    class Meta:
        model = State
        fields = ["id", "name", "color", "group"]
        read_only_fields = fields
