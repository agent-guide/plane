from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orchestration", "0021_businessapproval_answered_by"),
    ]

    operations = [
        migrations.AddField(
            model_name="noderuntimerecord",
            name="round_started_at",
            field=models.DateTimeField(null=True, blank=True),
        ),
    ]
