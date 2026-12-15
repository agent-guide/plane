from django.db import migrations


def isolate_unknown_application_rows(apps, schema_editor):
    """将 0026 中 application_id 为空的行改为按工作区隔离。

    0026 把归属键从工作区改为「应用 × 租户 × 部署」时，历史回填工作区可能
    尚无 application_id。空值不是同一个应用：不同应用的工作区若合并，会错误
    共用上游的一次性凭据。改为 workspace:<工作区 id> 隔离，后续补录真实应用 ID
    时由 direct_call._scope_row 收编到真实应用归属。
    已删除工作区的行以 legacy:<行 id> 保证唯一，避免误合并。
    """
    Credential = apps.get_model("orchestration", "DirectCallCredential")
    for row in Credential.objects.filter(application_id="").iterator():
        if row.workspace_id:
            row.application_id = f"workspace:{row.workspace_id}"
        else:
            row.application_id = f"legacy:{row.id}"
        row.save(update_fields=["application_id"])


class Migration(migrations.Migration):

    dependencies = [
        ("orchestration", "0026_directcallcredential_shared_per_application"),
    ]

    operations = [
        migrations.RunPython(isolate_unknown_application_rows, migrations.RunPython.noop),
    ]
