from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("orchestration", "0023_workspaceorchestrationbinding_application_id"),
    ]

    operations = [
        # 多会话模型（2026-12-13，agent-teams-ui-redesign §7.2）：同一
        # （团队,成员,发起人）允许并存多个活跃会话——三竖栏「员工 → 多个
        # 会话」与「新会话」的前提。仅撤销唯一性，存量数据不动。
        migrations.RemoveConstraint(
            model_name="agentconversation",
            name="uniq_active_agent_conversation",
        ),
    ]
