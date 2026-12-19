# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.db import migrations


def close_terminal_active_nodes(apps, schema_editor):
    NodeRuntimeRecord = apps.get_model("orchestration", "NodeRuntimeRecord")
    NodeRuntimeRecord.objects.filter(
        execution__business_status__in=["failed", "completed", "cancelled"],
        status__in=["running", "retrying", "waiting_human"],
    ).update(status="cancelled")


class Migration(migrations.Migration):
    dependencies = [("orchestration", "0032_branch_selection_approval")]
    operations = [migrations.RunPython(close_terminal_active_nodes, migrations.RunPython.noop)]
