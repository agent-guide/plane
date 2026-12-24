# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("orchestration", "0036_nodertimerecord_issue_link")]
    operations = [
        migrations.AddField(
            model_name="businessapproval",
            name="branch_supplements",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
