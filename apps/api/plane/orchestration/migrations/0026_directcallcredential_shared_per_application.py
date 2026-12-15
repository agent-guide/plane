import django.db.models.deletion
import django.db.models as models
from django.db import migrations


def backfill_and_merge(apps, schema_editor):
    """凭据归属键改为 (application, tenant, deployment)。

    上游一张数据凭证属于「应用 × 部署」且只交付一次，不含工作区；此前按
    (workspace, deployment) 各存各领，多个工作区绑定同一应用时会互相抢占
    （12-14 生产实证）。本迁移给存量行回填归属键，并把同键的重复行合并。

    钥匙是一次性交付的（丢了须管理员轮换），所以合并时**不丢任何未过期的钥匙**：
    同键多行时保留「未过期且更新时间最新」的那行，被合并掉的行若也未过期，
    留一条 warning 日志供人工确认后轮换。
    """
    import logging

    from django.utils import timezone as dj_tz

    logger = logging.getLogger("plane.orchestration.migrations")
    Credential = apps.get_model("orchestration", "DirectCallCredential")
    Binding = apps.get_model("orchestration", "WorkspaceOrchestrationBinding")

    # ① 回填：按首次领取方的工作区绑定补 application_id / tenant_id
    binding_by_workspace = {}
    for binding in Binding.objects.all().iterator():
        binding_by_workspace[str(binding.workspace_id)] = (binding.application_id or "", binding.tenant_id or "")
    for row in Credential.objects.all().iterator():
        application_id, tenant_id = binding_by_workspace.get(str(row.workspace_id), ("", ""))
        if (row.application_id, row.tenant_id) != (application_id, tenant_id):
            row.application_id, row.tenant_id = application_id, tenant_id
            row.save(update_fields=["application_id", "tenant_id"])

    # ② 合并：同 (application, tenant, deployment) 多行 → 保留未过期且最新的一行
    now = dj_tz.now()
    seen: dict[tuple[str, str, str], object] = {}
    for row in Credential.objects.order_by("updated_at").iterator():  # 旧→新，后到的覆盖
        key = (row.application_id, row.tenant_id, row.deployment_id)
        kept = seen.get(key)
        if kept is None:
            seen[key] = row
            continue
        # row 比 kept 新；两者谁未过期谁优先，都有效则取新的
        keep, drop = (row, kept) if not (row.expires_at and row.expires_at <= now) else (kept, row)
        if drop.expires_at and drop.expires_at > now:
            logger.warning(
                "direct_call 凭据合并：丢弃了一把未过期的钥匙 deploy=%s credential=%s"
                "（同应用多工作区重复领取，需人工确认后轮换）",
                drop.deployment_id, drop.credential_id,
            )
        drop.delete()
        seen[key] = keep


class Migration(migrations.Migration):

    dependencies = [
        ("orchestration", "0025_agentconversation_backfill_title"),
    ]

    operations = [
        migrations.AddField(
            model_name="directcallcredential",
            name="application_id",
            field=models.CharField(default="", max_length=128),
        ),
        migrations.AddField(
            model_name="directcallcredential",
            name="tenant_id",
            field=models.CharField(default="", max_length=64),
        ),
        migrations.AlterField(
            model_name="directcallcredential",
            name="workspace",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="direct_call_credentials", to="db.workspace"),
        ),
        # 先回填归属键并合并重复行，再换唯一约束（否则同键多行会让加约束失败）
        migrations.RunPython(backfill_and_merge, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="directcallcredential",
            name="uniq_direct_cred_ws_deployment",
        ),
        migrations.AddConstraint(
            model_name="directcallcredential",
            constraint=models.UniqueConstraint(
                fields=("application_id", "tenant_id", "deployment_id"),
                name="uniq_direct_cred_app_tenant_deployment",
            ),
        ),
    ]
