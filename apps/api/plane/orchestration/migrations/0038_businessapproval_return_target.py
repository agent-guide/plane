# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("orchestration", "0037_businessapproval_branch_supplements")]
    operations = [
        migrations.AddField(
            model_name="businessapproval",
            name="return_target",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
