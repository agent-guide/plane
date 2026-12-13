import django.db.migrations


def backfill_titles(apps, schema_editor):
    """存量会话补标题：单会话时期标题恒为空（列表回员工名），多会话后同
    员工的会话在列表里全是同一个名字。按现行规则（首条用户消息，压平
    换行、截断 40 字，见 chat_views.CONVERSATION_TITLE_MAX_LEN）一次性回填；
    没有用户消息的会话保持空（列表回员工名 / 新会话）。"""
    AgentConversation = apps.get_model("orchestration", "AgentConversation")
    for conversation in AgentConversation.objects.filter(title=""):
        first = (
            conversation.messages.filter(role="user").order_by("created_at").first()
        )
        if first is None:
            continue
        text = " ".join(str((first.content or {}).get("text") or "").split())[:40]
        if text:
            conversation.title = text
            conversation.save(update_fields=["title"])


class Migration(django.db.migrations.Migration):

    dependencies = [
        ("orchestration", "0024_remove_agentconversation_uniq_active"),
    ]

    operations = [
        django.db.migrations.RunPython(backfill_titles, django.db.migrations.RunPython.noop),
    ]
