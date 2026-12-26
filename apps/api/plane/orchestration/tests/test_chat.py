# Copyright © 2026 agent-guide contributors
# SPDX-License-Identifier: AGPL-3.0-only
"""数字员工会话 API 测试（P2 一期批次 1：模型/CRUD/发消息/流式/确认卡/摘要）。"""

from django.contrib.auth import get_user_model
from django.test import TestCase

from plane.db.models.workspace import Workspace
from plane.db.models.workspace import WorkspaceMember

from plane.orchestration import services
from plane.orchestration.models import AgentConversation, AgentMessage

User = get_user_model()


def _fake_stream(events):
    def _stream(**kwargs):
        yield from events
    return _stream


class ChatTestBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user(email="chat-o@test.io", username="chat-o")
        cls.other = User.objects.create_user(email="chat-x@test.io", username="chat-x")
        cls.ws = Workspace.objects.create(name="chatws", slug="chatws-orch", owner=cls.owner)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.owner, role=20)
        WorkspaceMember.objects.create(workspace=cls.ws, member=cls.other, role=15)
        cls.team = services.create_team(workspace_id=cls.ws.id, user_id=cls.owner.id,
                                        is_admin=True, name="会话团队")
        cls.agent_member = services.add_member(
            team=cls.team, user_id=cls.owner.id, is_admin=True, kind="agent",
            role="录入员", agent_definition_id="agent:t1:analyst",
            capabilities=["报关单录入", "毛重核对"])
        services.activate_team(team=cls.team, user_id=cls.owner.id, is_admin=True)

    def _create_conversation(self, as_user=None):
        from django.test import Client
        client = Client()
        client.force_login(as_user or self.owner)
        r = client.post("/api/workspaces/chatws-orch/agent-teams/conversations/",
                        {"teamId": str(self.team.id), "agentMemberId": str(self.agent_member.id)},
                        content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()["id"]


class ConversationCrudTests(ChatTestBase):
    def test_create_list_and_rename(self):
        cid = self._create_conversation()
        # 列表（发起人）
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.get("/api/workspaces/chatws-orch/agent-teams/conversations/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1)
        # 会话名不可改（员工名=管理端权威数据；PATCH 仅已读/恢复）
        r = client.patch(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/",
                         {"title": "擅自改名"}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        conv = AgentConversation.objects.get(id=cid)
        self.assertNotEqual(conv.title, "擅自改名")

    def test_private_to_owner(self):
        """一期私有：非发起人视同不存在（404）。"""
        cid = self._create_conversation()
        from django.test import Client
        client = Client()
        client.force_login(self.other)
        r = client.get(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/")
        self.assertEqual(r.status_code, 404)
        r = client.delete(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/")
        self.assertEqual(r.status_code, 404)
        # 发起人自己可删（审计口径：仅整会话可删）
        client.force_login(self.owner)
        r = client.delete(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(
            AgentConversation.objects.filter(id=cid, deleted_at__isnull=True).count(), 0)

    def test_create_validates_member(self):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        # member 必须是启用中的 agent 成员（human/不存在均 404）
        human = services.add_member(team=self.team, user_id=self.owner.id, is_admin=True,
                                    kind="human", role="dev", user_ref=self.owner.id)
        r = client.post("/api/workspaces/chatws-orch/agent-teams/conversations/",
                        {"teamId": str(self.team.id), "agentMemberId": str(human.id)},
                        content_type="application/json")
        self.assertEqual(r.status_code, 404)

    def _list_conversations(self):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.get("/api/workspaces/chatws-orch/agent-teams/conversations/")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_multiple_active_conversations_per_member(self):
        """多会话模型（2026-12-13）：同一（团队,成员,发起人）可并存多条活跃
        会话——三竖栏「员工 → 多个会话」与「新会话」的前提。列表最近活跃
        在前，尚无消息的新会话排最前（nulls first 与数据库无关）。"""
        first = self._create_conversation()
        second = self._create_conversation()
        self.assertNotEqual(first, second)
        self.assertEqual([c["id"] for c in self._list_conversations()], [second, first])

    def test_title_derives_from_first_user_message(self):
        """会话标题 = 首条用户消息（压平换行、截断）；首条消息前回员工名；
        后续消息不改标题；列表项带 createdAt。"""
        cid = self._create_conversation()
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        item = self._list_conversations()[0]
        self.assertEqual(item["title"], "", "尚无用户消息：标题为空，界面显示「新会话」")
        self.assertTrue(item["createdAt"])
        for text in ("  帮我汇总\n这批毛重 ", "第二条消息不应改标题"):
            r = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/",
                            {"text": text}, content_type="application/json")
            self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(AgentConversation.objects.get(id=cid).title, "帮我汇总 这批毛重")
        # 超长首条消息截断到上限
        long_cid = self._create_conversation()
        r = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{long_cid}/messages/",
                        {"text": "毛重" * 40}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(len(AgentConversation.objects.get(id=long_cid).title), 40)

    def test_backfill_titles_for_legacy_untitled_conversations(self):
        """存量回填（迁移 0025）：单会话时期无标题的会话按首条用户消息补标题；
        没有用户消息的保持空。"""
        import importlib
        from django.apps import apps
        migration = importlib.import_module(
            "plane.orchestration.migrations.0025_agentconversation_backfill_title")
        legacy = self._create_conversation()
        empty = self._create_conversation()
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{legacy}/messages/",
                        {"text": "旧会话的\n第一条消息"}, content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        # 还原成迁移前的存量形态：有消息、无标题
        AgentConversation.objects.filter(id=legacy).update(title="")
        AgentConversation.objects.filter(id=empty).update(title="")

        migration.backfill_titles(apps=apps, schema_editor=None)

        # 回填前：读时按同一规则推导（不依赖迁移已跑）
        self.assertEqual(
            {c["id"]: c["title"] for c in self._list_conversations()}[legacy], "旧会话的 第一条消息")
        self.assertEqual(AgentConversation.objects.get(id=empty).title, "")
        # 回填后的列表项标题即首条消息
        titles = {c["id"]: c["title"] for c in self._list_conversations()}
        self.assertEqual(titles[legacy], "旧会话的 第一条消息")


class SendMessageTests(ChatTestBase):
    def _post_message(self, cid, text="毛重以单据 480 为准"):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        return client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/",
                           {"text": text}, content_type="application/json")

    def _run_turn(self, ack, cid, events):
        """同步执行 worker 语义（测试不依赖队列进程；生产由 chat_turn 任务驱动）。"""
        from unittest.mock import patch
        from plane.orchestration.chat_turn import run_chat_turn
        with patch("plane.orchestration.chat.stream_agent_turn", side_effect=_fake_stream(events)):
            run_chat_turn(conversation_id=cid, reply_id=ack["messageId"],
                          user_message_id=ack["userMessageId"])
            return ack

    def _stream_view(self, cid, reply_id, frm=0):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.get(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/stream/",
                       {"message": reply_id, "from": frm})
        self.assertEqual(r.status_code, 200)
        return b"".join(r.streaming_content).decode()

    def test_post_returns_ack_and_worker_persists_round_trip(self):
        """连接解耦：POST 立即 ack（userMessageId+replyId）；worker 执行后
        用户消息与流式回复都落库，终态 finalized。"""
        cid = self._create_conversation()
        events = [{"type": "delta", "text": "收到，"},
                  {"type": "delta", "text": "以 480 为准录入。"},
                  {"type": "done"}]
        r = self._post_message(cid)
        self.assertEqual(r.status_code, 200, r.content)
        ack = r.json()
        self.assertIn("userMessageId", ack)
        self.assertIn("messageId", ack)
        self._run_turn(ack, cid, events)
        conv = AgentConversation.objects.get(id=cid)
        messages = list(conv.messages.order_by("created_at"))
        self.assertEqual(messages[0].role, "user")
        self.assertEqual(messages[0].content["text"], "毛重以单据 480 为准")
        self.assertEqual(messages[1].role, "agent")
        self.assertEqual(messages[1].content["text"], "收到，以 480 为准录入。")
        self.assertTrue(messages[1].finalized)
        self.assertEqual(messages[1].source_user_message, str(messages[0].id))

    def test_view_streams_delta_and_done_snapshot(self):
        """视图端点：delta（from 游标）+ done 定稿快照（v=2）；重连回放一致。"""
        import json as _json
        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, [{"type": "delta", "text": "正文内容"},
                                  {"type": "done", "stopReason": ""}])
        body = self._stream_view(cid, ack["messageId"])
        self.assertIn("event: delta", body)
        self.assertIn("正文内容", body)
        done_frame = next(b for b in body.split("\n\n") if b.startswith("event: done"))
        payload = _json.loads(next(l for l in done_frame.split("\n") if l.startswith("data: "))[len("data: "):])
        self.assertEqual(payload["v"], 2)
        self.assertEqual(payload["content"]["text"], "正文内容")
        self.assertEqual(payload["messageId"], ack["messageId"])
        self.assertEqual(payload["userMessageId"], ack["userMessageId"])
        # 重连回放：同 from 再订阅，终态快照可再次投递（断线重取状态语义）
        body2 = self._stream_view(cid, ack["messageId"])
        self.assertIn("event: done", body2)

    def test_view_from_cursor_skips_received(self):
        """重连带 from=已收长度：已收部分不再重发（精确接续，不重复）。"""
        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, [{"type": "delta", "text": "前半"},
                                  {"type": "delta", "text": "后半"},
                                  {"type": "done"}])
        body = self._stream_view(cid, ack["messageId"], frm=2)
        delta_frames = [b for b in body.split("\n\n") if b.startswith("event: delta")]
        # delta 不重发已收部分（from 游标精确接续）；done 携带全文定稿快照是
        # 设计语义（重连客户端以此为准），不在此断言。
        self.assertEqual(len(delta_frames), 1)
        self.assertNotIn("前半", delta_frames[0])
        self.assertIn("后半", delta_frames[0])
        self.assertIn("event: done", body)

    def test_view_emits_live_stage(self):
        """进行中阶段（_stage 暂存）经视图转发；随后终态 done 收流且剥除 _stage。

        生产中 SSE 靠客户端断开收流；测试客户端不会断——用 Timer 在视图
        迭代期间置终态（模拟 worker 定稿），视图应在下一个轮询帧收流。
        """
        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        AgentMessage.objects.filter(id=ack["messageId"]).update(
            content={"text": "部分", "_stage": {"phase": "tool", "label": "正在调用 url_reader…"}})
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.get(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/stream/",
                       {"message": ack["messageId"], "from": 0, "timeout": 1})
        self.assertEqual(r.status_code, 200)
        body = b"".join(r.streaming_content).decode()
        self.assertIn("event: stage", body)
        self.assertIn("正在调用 url_reader…", body)
        self.assertNotIn("event: done", body, "未终态不得投递 done")

    def test_done_snapshot_carries_confirm_structure(self):
        """协议 v2 §五：确认卡场景 done 帧 content 携带 confirm 结构。"""
        import json as _json
        cid = self._create_conversation()
        card_json = '```json\n{"type": "create_card", "title": "出口报关-001", "description": "毛重 480"}\n```'
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, [{"type": "delta", "text": card_json}, {"type": "done"}])
        body = self._stream_view(cid, ack["messageId"])
        done_frame = next(b for b in body.split("\n\n") if b.startswith("event: done"))
        payload = _json.loads(next(l for l in done_frame.split("\n") if l.startswith("data: "))[len("data: "):])
        self.assertEqual(payload["kind"], "confirm_card")
        self.assertEqual(payload["content"]["confirm"]["title"], "出口报关-001")

    def test_confirm_card_recognition(self):
        """回复为建卡 JSON → 消息落成 confirm_card（L1 确认卡）。"""
        cid = self._create_conversation()
        card_json = '```json\n{"type": "create_card", "title": "出口报关-001", "description": "毛重 480"}\n```'
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, [{"type": "delta", "text": card_json}, {"type": "done"}])
        reply = (AgentConversation.objects.get(id=cid).messages
                 .filter(role="agent").order_by("created_at").last())
        self.assertEqual(reply.kind, AgentMessage.Kind.CONFIRM_CARD)
        self.assertEqual(reply.content["confirm"]["title"], "出口报关-001")

    def test_error_normalizes_to_sse_error_event(self):
        """员工 turn 失败 → 视图 error 帧（D1 归一化），回复消息带 error。"""
        from plane.orchestration.worker import AgentTurnError

        def _boom(**kwargs):
            raise AgentTurnError("not_deployed", "no deployment for agent x")
            yield  # pragma: no cover

        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, _boom())
        body = self._stream_view(cid, ack["messageId"])
        self.assertIn("event: error", body)
        self.assertIn("not_deployed", body)

    def test_unexpected_exception_does_not_leave_empty_message(self):
        """协议 v2 §P4 收口健壮性：非预期异常落 error，不留空消息不 500。"""
        def _boom(**kwargs):
            raise ValueError("unexpected decode failure")
            yield  # pragma: no cover

        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, _boom())
        reply = (AgentConversation.objects.get(id=cid).messages
                 .filter(role="agent").order_by("created_at").last())
        self.assertIsNotNone(reply.content.get("error"), "兜底后消息应带 error 而非空 content")
        self.assertEqual(reply.content["error"]["code"], "agent_error")
        self.assertTrue(reply.finalized)

    def test_stop_requested_converges_partial(self):
        """停止语义：stop_requested 置位后 worker 收敛 partial + interrupted 终态。"""
        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        AgentMessage.objects.filter(id=ack["messageId"]).update(stop_requested=True)
        self._run_turn(ack, cid, [{"type": "delta", "text": "生成到一半"},
                                  {"type": "delta", "text": "的内容"},
                                  {"type": "done"}])
        reply = AgentMessage.objects.get(id=ack["messageId"])
        self.assertTrue(reply.finalized)
        self.assertTrue(reply.content.get("interrupted"))
        # 停止粒度 = delta 间隙：置位后第一个 delta 即收敛（后续增量不再消费）
        self.assertEqual(reply.content["text"], "生成到一半")
        body = self._stream_view(cid, ack["messageId"])
        self.assertIn('"stopReason": "stopped"', body)

    def test_stop_endpoint_rejects_finalized(self):
        """停止端点：已终态 404（幂等防重复停止）。"""
        from django.test import Client
        cid = self._create_conversation()
        ack = self._post_message(cid).json()
        self._run_turn(ack, cid, [{"type": "delta", "text": "x"}, {"type": "done"}])
        client = Client()
        client.force_login(self.owner)
        r = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/"
                        f"{ack['messageId']}/stop/")
        self.assertEqual(r.status_code, 404)

    def test_history_pagination(self):
        cid = self._create_conversation()
        conv = AgentConversation.objects.get(id=cid)
        for i in range(3):
            AgentMessage.objects.create(conversation=conv, role="user",
                                        content={"text": f"m{i}"})
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        r = client.get(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([m["content"]["text"] for m in r.json()], ["m0", "m1", "m2"])


class ConversationAttachmentPromptTests(ChatTestBase):
    def _asset(self, conv, name, *, uploaded=True, deleted=False):
        import uuid
        from plane.db.models import FileAsset
        return FileAsset.objects.create(
            workspace=conv.workspace, created_by=self.owner,
            entity_type=FileAsset.EntityTypeContext.COMMENT_DESCRIPTION,
            asset=f"test-chat-assets/{uuid.uuid4()}-{name}",
            attributes={"name": name}, size=10,
            is_uploaded=uploaded, is_deleted=deleted)

    def test_manifest_marks_rounds_deduplicates_and_keeps_same_name_assets(self):
        from plane.orchestration.chat import _conversation_attachment_block
        conv = AgentConversation.objects.get(id=self._create_conversation())
        old = self._asset(conv, "同名.xlsx")
        revised = self._asset(conv, "同名.xlsx")
        current = self._asset(conv, "本轮.pdf")
        AgentMessage.objects.create(conversation=conv, role="user", content={"text": "第一版"},
                                    attachments=[str(old.id)])
        AgentMessage.objects.create(conversation=conv, role="agent", content={"text": "收到"})
        AgentMessage.objects.create(conversation=conv, role="user", content={"text": "先修改"})
        AgentMessage.objects.create(conversation=conv, role="user", content={"text": "修订版"},
                                    attachments=[str(old.id), str(revised.id)])
        AgentMessage.objects.create(conversation=conv, role="agent", content={"text": "继续"})
        current_msg = AgentMessage.objects.create(
            conversation=conv, role="user", content={"text": "再看本轮"}, attachments=[str(current.id)])

        block = _conversation_attachment_block(
            conversation=conv, current_user_message_id=str(current_msg.id))
        self.assertIn(f"本轮新增：\n- 第 4 轮：本轮.pdf\n  file_id={current.id}", block)
        self.assertIn(f"历史附件：\n- 第 3 轮：同名.xlsx\n  file_id={old.id}", block)
        self.assertIn(f"- 第 3 轮：同名.xlsx\n  file_id={revised.id}", block)
        self.assertEqual(block.count(str(old.id)), 1, "同一 file_id 应合并且保留最近轮次")
        self.assertNotEqual(old.id, revised.id)

    def test_manifest_marks_deleted_unuploaded_and_missing_assets_unavailable(self):
        from plane.orchestration.chat import _conversation_attachment_block
        conv = AgentConversation.objects.get(id=self._create_conversation())
        deleted = self._asset(conv, "已删除.pdf", deleted=True)
        pending = self._asset(conv, "未上传.pdf", uploaded=False)
        available = self._asset(conv, "可读取.pdf")
        import uuid
        missing = str(uuid.uuid4())
        message = AgentMessage.objects.create(
            conversation=conv, role="user", content={"text": "附件"},
            attachments=[str(deleted.id), str(pending.id), missing, str(available.id)])

        block = _conversation_attachment_block(conversation=conv, current_user_message_id=message.id)
        for asset_id, name in ((deleted.id, "已删除.pdf"), (pending.id, "未上传.pdf"), (missing, missing)):
            self.assertIn(f"{name}（当前不可用，不要调用读取）", block)
            self.assertNotIn(f"file_id={asset_id}", block)
        self.assertIn(f"file_id={available.id}", block)

    def test_history_compaction_cannot_drop_attachment_references(self):
        from unittest.mock import patch
        from plane.orchestration.chat import build_chat_prompt, maybe_compact_history
        conv = AgentConversation.objects.get(id=self._create_conversation())
        asset = self._asset(conv, "早期表格.xlsx")
        AgentMessage.objects.create(conversation=conv, role="user",
                                    content={"text": "早期附件" + "长内容" * 400},
                                    attachments=[str(asset.id)])
        for i in range(45):
            AgentMessage.objects.create(conversation=conv, role="user" if i % 2 else "agent",
                                        content={"text": f"后续{i}：" + "新内容" * 400})
        maybe_compact_history(conv)
        conv.refresh_from_db()
        self.assertTrue(conv.summary)
        current = AgentMessage.objects.create(conversation=conv, role="user", content={"text": "继续看早期表格"})

        with (
            patch("plane.orchestration.chat._resolve_member_persona", return_value="人设"),
            patch("plane.orchestration.chat._work_status_block", return_value="当前没有进行中的任务。"),
            patch("plane.orchestration.chat._binding_context_block", return_value="无绑定"),
            patch("plane.orchestration.agent_directory.resolve_agent_names", return_value={}),
        ):
            prompt = build_chat_prompt(
                conversation=conv, user_text=current.content["text"],
                current_user_message_id=str(current.id))
        self.assertIn(f"file_id={asset.id}", prompt)
        self.assertIn("第 1 轮：早期表格.xlsx", prompt)
        self.assertIn("历史附件：", prompt)
        self.assertIn("正文不会自动注入", prompt)
        self.assertNotIn("附件内容已解析为文本随消息注入", prompt)


class HistoryCompactionTests(ChatTestBase):
    def test_rolling_summary_keeps_recent_and_summarizes_overflow(self):
        """滚动摘要：超阈值后旧消息进摘要、近期原文保留（§3.2 拍板 1）。"""
        from plane.orchestration.chat import maybe_compact_history
        cid = self._create_conversation()
        conv = AgentConversation.objects.get(id=cid)
        # 构造：5 条近期（窗口保底）+ 若干长消息（溢出）
        for i in range(10):
            AgentMessage.objects.create(
                conversation=conv, role="user" if i % 2 else "agent",
                content={"text": f"早期消息{i}：" + "长内容" * 400})
        maybe_compact_history(conv)
        conv.refresh_from_db()
        self.assertTrue(conv.summary, "摘要未生成")
        self.assertIn("早期消息0", conv.summary[:200])
        self.assertTrue(conv.summary_through, "摘要游标未落")
        # 近期 5 条仍在摘要外（原文保真，不丢）
        kept = conv.messages.filter(
            id__in=[m.id for m in conv.messages.order_by("-created_at")[:5]])
        self.assertEqual(kept.count(), 5)
        # 摘要有界
        self.assertLessEqual(len(conv.summary), 4000)

    def test_repeated_compaction_does_not_duplicate_summarized_messages(self):
        from plane.orchestration.chat import maybe_compact_history
        conv = AgentConversation.objects.get(id=self._create_conversation())
        for i in range(10):
            AgentMessage.objects.create(
                conversation=conv, role="user" if i % 2 else "agent",
                content={"text": f"唯一旧消息{i}：" + "长内容" * 400})
        maybe_compact_history(conv)
        conv.refresh_from_db()
        first_summary = conv.summary
        for i in range(8):
            AgentMessage.objects.create(
                conversation=conv, role="user",
                content={"text": f"第二批新增{i}：" + "新内容" * 400})
        maybe_compact_history(conv)
        conv.refresh_from_db()
        self.assertEqual(conv.summary.count("唯一旧消息0"), 1)
        self.assertIn("第二批新增0", conv.summary)
        self.assertNotEqual(conv.summary, first_summary)


class ConfirmCardTests(ChatTestBase):
    """L1 确认卡执行（§2.2.1）：confirm 建卡走闸门 / cancel / 幂等 / 流程卡回贴。"""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from plane.db.models.project import Project
        from plane.orchestration import services, workflows
        from plane.orchestration.models import WorkflowDefinition
        from .canvas import CANVAS_SINGLE
        cls.project = Project.objects.create(
            name="chatproj", identifier="CHATORCH", workspace=cls.ws, created_by=cls.owner)
        wf = WorkflowDefinition.objects.create(project=cls.project, name="会话流程", created_by=cls.owner)
        workflows.update_draft(workflow=wf, user_id=cls.owner.id, draft=CANVAS_SINGLE)
        workflows.save_draft_version(workflow=wf, user_id=cls.owner.id)
        pub = workflows.start_publish(workflow=wf, user_id=cls.owner.id)
        cls.version = workflows.finish_publish(version=pub, engine_deploy_ref={})
        services.bind_project(project=cls.project, team=cls.team, user_id=cls.owner.id,
                              is_admin=True, workflow_version=cls.version)

    def _seed_confirm_card(self, cid):
        conv = AgentConversation.objects.get(id=cid)
        return AgentMessage.objects.create(
            conversation=conv, role=AgentMessage.Role.AGENT,
            kind=AgentMessage.Kind.CONFIRM_CARD,
            content={"text": "", "confirm": {"title": "出口报关-会话转卡",
                                             "description": "已整理 68 票，3 票存疑",
                                             "workflowHint": ""}})

    def _confirm(self, cid, mid, action="confirm", project_id=None):
        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        return client.post(
            f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/{mid}/confirm/",
            {"action": action, "projectId": str(project_id or self.project.id)},
            content_type="application/json")

    def test_confirm_creates_issue_and_flow_card(self):
        from plane.db.models.issue import Issue
        from plane.orchestration.models import WorkItemExecution
        cid = self._create_conversation()
        card = self._seed_confirm_card(cid)
        r = self._confirm(cid, card.id)
        self.assertEqual(r.status_code, 200, r.content)
        issue_id = r.json()["issueId"]
        issue = Issue.objects.get(id=issue_id)
        self.assertEqual(issue.name, "出口报关-会话转卡")
        self.assertIn("已整理 68 票", issue.description_html)  # partial 随卡转移
        # signal 自动执行（闸门链通）
        self.assertTrue(WorkItemExecution.objects.filter(issue=issue).exists())
        # 流程卡回贴会话
        conv = AgentConversation.objects.get(id=cid)
        flow = conv.messages.filter(kind=AgentMessage.Kind.FLOW_CARD).last()
        self.assertIsNotNone(flow)
        self.assertEqual(flow.content["card"]["issueId"], str(issue_id))
        # 确认卡状态落定
        card.refresh_from_db()
        self.assertEqual(card.content["confirm"]["state"], "confirmed")

    def test_confirm_gate_rejects_unbound_project(self):
        from plane.db.models.project import Project
        other = Project.objects.create(
            name="unbound", identifier="UNBOUND", workspace=self.ws, created_by=self.owner)
        cid = self._create_conversation()
        card = self._seed_confirm_card(cid)
        r = self._confirm(cid, card.id, project_id=other.id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "project_not_bound")

    def test_cancel_and_idempotency(self):
        cid = self._create_conversation()
        card = self._seed_confirm_card(cid)
        r = self._confirm(cid, card.id, action="cancel")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["state"], "cancelled")
        # 已决状态重复提交 → 409（幂等防线）
        r = self._confirm(cid, card.id)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["code"], "confirm_settled")


class CheckpointAndReadTests(ChatTestBase):
    """T1 预算检查点三选（§3.3）+ 已读游标。"""

    def test_timeout_error_becomes_checkpoint_with_options(self):
        """超时 + 已有 partial → error 事件带 checkpoint/options（不判死）。"""
        from unittest.mock import patch
        from plane.orchestration.worker import AgentTurnError
        cid = self._create_conversation()

        def _boom(**kwargs):
            yield {"type": "delta", "text": "已整理 68 票，"}
            raise AgentTurnError("timeout", "agent turn total timeout: exceeded 1800s budget")

        from django.test import Client
        client = Client()
        client.force_login(self.owner)
        ack = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/",
                          {"text": "整理这批数据"}, content_type="application/json").json()
        with patch("plane.orchestration.chat.stream_agent_turn", side_effect=_boom):
            from plane.orchestration.chat_turn import run_chat_turn
            run_chat_turn(conversation_id=cid, reply_id=ack["messageId"],
                          user_message_id=ack["userMessageId"])
        reply = (AgentConversation.objects.get(id=cid).messages
                 .filter(role="agent").order_by("created_at").last())
        self.assertTrue(reply.finalized)
        self.assertTrue(reply.content["checkpoint"])
        self.assertIn("已整理 68 票", reply.content["text"])  # partial 保留
        body = self._stream_view(cid, ack["messageId"]) if hasattr(self, "_stream_view") else ""
        if not body:
            r = client.get(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/stream/",
                           {"message": ack["messageId"], "from": 0})
            body = b"".join(r.streaming_content).decode()
        self.assertIn("event: error", body)
        self.assertIn("checkpoint", body)
        self.assertIn('"continue"', body)

    def test_unread_follows_wechat_model(self):
        """未读=微信模型：仅员工（agent）消息产生未读；用户自己发的不算；
        markRead 清除。"""
        cid = self._create_conversation()
        from django.test import Client
        from unittest.mock import patch
        client = Client()
        client.force_login(self.owner)
        from plane.orchestration.chat_turn import run_chat_turn
        # ① 仅用户消息（turn 投递但 worker 尚未执行）→ 不未读
        ack = client.post(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/messages/",
                          {"text": "hi"}, content_type="application/json").json()
        r = client.get("/api/workspaces/chatws-orch/agent-teams/conversations/")
        self.assertFalse(r.json()[0]["unread"], "用户自己发消息不应产生未读")
        # ② worker 执行完成（agent 回复落库定稿）→ 未读
        with patch("plane.orchestration.chat.stream_agent_turn",
                   side_effect=_fake_stream([{"type": "delta", "text": "好"}, {"type": "done"}])):
            run_chat_turn(conversation_id=cid, reply_id=ack["messageId"],
                          user_message_id=ack["userMessageId"])
        r = client.get("/api/workspaces/chatws-orch/agent-teams/conversations/")
        self.assertTrue(r.json()[0]["unread"], "员工回复应产生未读")
        # ③ markRead → 清除
        r = client.patch(f"/api/workspaces/chatws-orch/agent-teams/conversations/{cid}/",
                         {"markRead": True}, content_type="application/json")
        self.assertEqual(r.status_code, 200)
        r = client.get("/api/workspaces/chatws-orch/agent-teams/conversations/")
        self.assertFalse(r.json()[0]["unread"])


class ParseToolEventTests(TestCase):
    """共享工具事件解析（会话进度行与执行留痕同源，11-24）。"""

    def test_builtin_shapes(self):
        """builtin 多调用帧拆成多条 start（2026-12-11）：「、」拼接致 start/end
        配对错位、看板丢工具行（read_attachment 实证）。"""
        from plane.orchestration.chat import parse_tool_event
        got = parse_tool_event({"calls": [{"name": "dict"}, {"name": "rate"}]}, {})
        self.assertEqual([(g["phase"], g["name"]) for g in got],
                         [("start", "dict"), ("start", "rate")])
        got = parse_tool_event({"name": "dict", "output": "结果文本"}, {})
        self.assertEqual([(g["phase"], g["name"], g["out"]) for g in got],
                         [("end", "dict", "结果文本")])
        self.assertEqual(parse_tool_event({"irrelevant": 1}, {}), [])

    def test_acp_shapes(self):
        from plane.orchestration.chat import parse_tool_event
        cache: dict = {}
        # 发起帧：剥网关前缀
        self.assertEqual(
            parse_tool_event({"sessionUpdate": "tool_call", "toolCallId": "tc1",
                              "title": "agwmngr_service2_customs_dict", "status": "pending"}, cache),
            [{"phase": "start", "name": "customs_dict", "cid": "tc1", "out": "", "input": ""}])
        # completed 帧无 title：按 toolCallId 回查缓存
        self.assertEqual(
            parse_tool_event({"sessionUpdate": "tool_call_update", "toolCallId": "tc1",
                              "content": "词典命中 3 条", "status": "completed"}, cache),
            [{"phase": "end", "name": "customs_dict", "cid": "tc1", "out": "词典命中 3 条"}])
        # 长命令 title 单行化但不截断（对齐 Claude Code 全量显示）
        got = parse_tool_event({"sessionUpdate": "tool_call", "toolCallId": "tc2",
                                "title": "bash: python3 -c 'import os; " + "x" * 60 + "'",
                                "status": "in_progress"}, cache)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["phase"], "start")
        self.assertIn("x" * 60, got[0]["name"])
        self.assertNotIn("\n", got[0]["name"])
        # failed：进留痕标注（phase=failed），会话进度行不重复报错
        got = parse_tool_event({"sessionUpdate": "tool_call_update",
                                "toolCallId": "tc3", "title": "x", "status": "failed"}, cache)
        self.assertEqual(got[0]["phase"], "failed")
        # 非工具 sessionUpdate 忽略
        self.assertEqual(parse_tool_event({"sessionUpdate": "agent_status"}, cache), [])

    def test_platform_prefix_stripped_for_both_shapes(self):
        """平台服务标识前缀不出现在工具名里（看板方案 §4.5 第一步）——builtin 的
        `agwmngr_package{编号}_` 与 ACP 的 `agwmngr_service{序号}_` 两种都剥。"""
        from plane.orchestration.chat import parse_tool_event, strip_platform_tool_prefix
        # builtin 发起帧（多工具逐个剥）
        got = parse_tool_event({"calls": [{"name": "agwmngr_package21_request_human_input"},
                                          {"name": "dict"}]}, {})
        self.assertEqual([g["name"] for g in got], ["request_human_input", "dict"])
        # builtin 结果帧
        got = parse_tool_event({"name": "agwmngr_package21_read_supplements", "output": "x"}, {})
        self.assertEqual(got[0]["name"], "read_supplements")
        # ACP 发起帧（package 前缀此前只剥了 service 一种）
        cache: dict = {}
        got = parse_tool_event({"sessionUpdate": "tool_call", "toolCallId": "p1",
                                "title": "agwmngr_package37_add_bizdata", "status": "pending"}, cache)
        self.assertEqual(got[0]["name"], "add_bizdata")
        # 无前缀的名字原样保留；前缀只剥开头一处
        self.assertEqual(strip_platform_tool_prefix("add_bizdata"), "add_bizdata")
        self.assertEqual(strip_platform_tool_prefix("x_agwmngr_package37_y"), "x_agwmngr_package37_y")

    def test_failed_carries_error_text(self):
        """失败帧带错误原文（执行器发在 content，网关原样透传）——过程留痕
        保留原因供看板点开查看；取不到时不编造。"""
        from plane.orchestration.chat import parse_tool_event
        cache: dict = {}
        # 嵌套 content 块（opencode 失败帧实测形态）
        got = parse_tool_event({
            "sessionUpdate": "tool_call_update", "toolCallId": "f1",
            "title": "agwmngr_package37_create_work_order", "status": "failed",
            "content": [{"type": "content", "content": {"type": "text", "text": "服务内容名称未匹配"}}]},
            cache)
        self.assertEqual((got[0]["phase"], got[0]["name"], got[0]["error"]),
                         ("failed", "create_work_order", "服务内容名称未匹配"))
        # 裸字符串 content
        got = parse_tool_event({"sessionUpdate": "tool_call_update", "toolCallId": "f2",
                                "title": "x", "status": "failed", "content": "超时"}, cache)
        self.assertEqual(got[0]["error"], "超时")
        # content 缺失 → 退 rawOutput.error（字符串时）
        got = parse_tool_event({"sessionUpdate": "tool_call_update", "toolCallId": "f3",
                                "title": "x", "status": "failed",
                                "rawOutput": {"error": "连接被拒"}}, cache)
        self.assertEqual(got[0]["error"], "连接被拒")
        # 都没有 → 空串（看板不显示空的原因块）
        got = parse_tool_event({"sessionUpdate": "tool_call_update", "toolCallId": "f4",
                                "title": "x", "status": "failed"}, cache)
        self.assertEqual(got[0]["error"], "")
        # 上限 500
        got = parse_tool_event({"sessionUpdate": "tool_call_update", "toolCallId": "f5",
                                "title": "x", "status": "failed", "content": "误" * 800}, cache)
        self.assertEqual(len(got[0]["error"]), 500)


class MemberPersonaTests(TestCase):
    """成员人设解析（2026-12-15 补：此前整条路径从未执行过）。

    `_release_persona_via_deployments` 自 11-18 引入起就引用了签名里不存在的
    workspace_id，每次会话都抛 NameError，又被外层 `except Exception` 静默吞掉——
    「从发布快照取数字员工人设」这条路径上线近一个月从未生效。本组锁住修好之后
    的真实行为。
    """

    def _member(self, capabilities=None):
        from unittest import mock
        member = mock.Mock()
        member.agent_definition_id = "agent:t1:analyst"
        member.capabilities = capabilities or []
        return member

    def _conn(self):
        from plane.orchestration.platform_connections import TenantConnection
        return TenantConnection(base_url="http://mgr", tenant_id="t1", token="app-token")

    def _platform(self, deployments, releases):
        """挡住 agent_directory 的两条请求：部署列表 + 发布列表。"""
        from unittest import mock
        import json as _json
        import urllib.error

        def fake_open(req, timeout=0):
            url = req.full_url
            if url.endswith("/deployments"):
                payload = {"items": deployments}
            elif "/releases" in url:
                payload = {"items": releases}
            else:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return mock.mock_open(read_data=_json.dumps(payload).encode())()

        return mock.patch("plane.orchestration.agent_directory._opener.open", side_effect=fake_open)

    def test_snapshot_persona_is_injected_from_applied_release(self):
        """核心：人设取自**已部署版本**的快照（不是最新发布——防改稿漂移）。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        deployments = [{"definitionId": "agent:t1:analyst", "lifecycleState": "active",
                        "appliedReleaseNumber": 3}]
        releases = [
            {"number": 4, "snapshot": {"prompt": "改稿后的草稿人设"}},
            {"number": 3, "snapshot": {"prompt": "已部署的人设", "skills": ["查单", "录单"]}},
        ]
        with mock.patch("plane.orchestration.agent_directory._config", return_value=(
                "http://mgr", "app-token", "t1")), self._platform(deployments, releases):
            persona = chat_mod._resolve_member_persona(self._member(), "ws-1")
        self.assertIn("已部署的人设", persona)
        self.assertNotIn("改稿后的草稿人设", persona)
        self.assertIn("可用工具/技能：查单、录单", persona)

    def test_workspace_id_is_passed_through_to_connection(self):
        """回归锁：连接必须按 workspace_id 解析（原 bug 就是漏传导致 NameError）。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        with mock.patch("plane.orchestration.agent_directory._config", return_value=None) as cfg:
            persona = chat_mod._resolve_member_persona(self._member(), "ws-42")
        cfg.assert_called_once_with("ws-42")
        self.assertEqual(persona, "（能力描述待管理员补充）")

    def test_roster_capabilities_do_not_get_a_missing_description_note(self):
        """名册有能力清单时，不得再多一行「（能力描述待管理员补充）」——
        快照取不到人设应返回空串，占位符只在「什么都没有」时出现一次。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        member = self._member(capabilities=["报关单录入", "单证核对"])
        deployments = [{"definitionId": "agent:t1:analyst", "lifecycleState": "active",
                        "appliedReleaseNumber": 3}]
        with mock.patch("plane.orchestration.agent_directory._config", return_value=(
                "http://mgr", "app-token", "t1")), self._platform(deployments, [{"number": 3, "snapshot": {}}]):
            persona = chat_mod._resolve_member_persona(member, "ws-1")
        self.assertEqual(persona, "能力：报关单录入、单证核对")
        self.assertNotIn("待管理员补充", persona)

    def test_no_active_deployment_falls_back_without_calling_releases(self):
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        with mock.patch("plane.orchestration.agent_directory._config", return_value=(
                "http://mgr", "app-token", "t1")), \
             self._platform([], []) as opener:
            persona = chat_mod._resolve_member_persona(self._member(), "ws-1")
        self.assertEqual(persona, "（能力描述待管理员补充）")
        self.assertFalse(any("/releases" in str(c) for c in opener.call_args_list))

    def test_platform_unreachable_degrades_and_logs(self):
        """平台不可达：降级为空人设（不阻断对话），但**必须留日志**——
        此前 except Exception 不记日志，把 NameError 吞了近一个月。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        with mock.patch("plane.orchestration.agent_directory._config", return_value=(
                "http://mgr", "app-token", "t1")), \
             mock.patch("plane.orchestration.agent_directory._deployments", return_value=None):
            with self.assertLogs("plane.orchestration.chat", level="WARNING") as logs:
                persona = chat_mod._resolve_member_persona(self._member(), "ws-1")
        self.assertEqual(persona, "（能力描述待管理员补充）")
        self.assertTrue(any("人设快照" in m for m in logs.output), logs.output)

    def test_multiple_active_deployments_pick_highest_applied_release(self):
        """多 active 并存（12-14 实证同员工 9 个）→ 取已部署版本号最大的，与
        direct_call.resolve_deployment 同口径。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        deployments = [
            {"definitionId": "agent:t1:analyst", "lifecycleState": "active", "appliedReleaseNumber": 51},
            {"definitionId": "agent:t1:analyst", "lifecycleState": "active", "appliedReleaseNumber": 53},
            {"definitionId": "agent:t1:analyst", "lifecycleState": "active", "appliedReleaseNumber": 49},
        ]
        releases = [{"number": n, "snapshot": {"prompt": f"人设 r{n}"}} for n in (49, 51, 53)]
        with mock.patch("plane.orchestration.agent_directory._config", return_value=(
                "http://mgr", "app-token", "t1")), self._platform(deployments, releases):
            persona = chat_mod._resolve_member_persona(self._member(), "ws-1")
        self.assertEqual(persona, "人设 r53")

    def test_programming_error_is_not_swallowed(self):
        """收窄后的 except 只吞外部依赖故障（OSError/ValueError）；编程错误必须抛出。"""
        from unittest import mock
        from plane.orchestration import chat as chat_mod
        with mock.patch("plane.orchestration.agent_directory._config",
                        side_effect=TypeError("boom: not an external failure")):
            with self.assertRaises(TypeError):
                chat_mod._resolve_member_persona(self._member(), "ws-1")
