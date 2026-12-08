from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orchestration", "0022_noderuntimerecord_round_started_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="workspaceorchestrationbinding",
            name="application_id",
            field=models.CharField(default="", max_length=128),
        ),
    ]
