# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    """实际作答人（12-08 单一真值：答复不投影评论，答者身份落事实源）。"""

    dependencies = [
        ("orchestration", "0020_noderuntimerecord_attempts"),
    ]

    operations = [
        migrations.AddField(
            model_name="businessapproval",
            name="answered_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="business_approvals_answered",
                null=True,
                blank=True,
                to=settings.AUTH_USER_MODEL,
            ),
        ),
    ]
